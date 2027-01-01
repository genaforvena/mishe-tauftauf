"""The per-device ping reading: a failed ping is never a pass, and the detector is UNKNOWN when silent.

Ping output is decoded from a fixture string; the detector judges rows from network/devices.jsonl.
"""
import importlib.util
import shutil
import socket
import struct
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sys.path.insert(0, str(REPO / "tools"))
devices = load(REPO / "tools" / "network_devices.py", "network_devices_under_test")
care = load(REPO / "checks" / "network-care.py", "network_care_devices_under_test")

REPLY = """PING 192.168.8.214 (192.168.8.214) 56(84) bytes of data.

--- 192.168.8.214 ping statistics ---
5 packets transmitted, 5 received, 0% packet loss, time 4006ms
rtt min/avg/max/mdev = 0.887/4.812/19.955/7.1 ms
"""
SILENT = """--- 192.168.8.214 ping statistics ---
5 packets transmitted, 0 received, 100% packet loss, time 4090ms
"""
NOW = 1_795_273_200.0


class DecodePing(unittest.TestCase):
    def test_reply_is_ok_with_figures(self):
        res = devices.nb.decode_ping(REPLY, 0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["avg_ms"], 4.812)
        self.assertEqual(res["max_ms"], 19.955)
        self.assertEqual(res["loss_pct"], 0.0)

    def test_total_loss_is_not_ok(self):
        res = devices.nb.decode_ping(SILENT, 1)
        self.assertFalse(res["ok"])

    def test_unreadable_output_is_not_a_pass(self):
        res = devices.nb.decode_ping("", 2)
        self.assertFalse(res["ok"])


class SteadyPingFields(unittest.TestCase):
    """The spaced ping pass is stored under its own prefixed keys, never over the burst's verdict."""

    def test_a_steady_reply_maps_under_prefixed_keys(self):
        fields = devices.nb.device_ping_steady_fields(devices.nb.decode_ping(REPLY, 0))
        self.assertEqual(fields, {"steady_loss_pct": 0.0, "steady_avg_ms": 4.812,
                                  "steady_max_ms": 19.955})
        self.assertNotIn("ok", fields)  # the burst's own verdict is never replaced

    def test_a_silent_steady_pass_records_no_figures(self):
        fields = devices.nb.device_ping_steady_fields(devices.nb.decode_ping(SILENT, 1))
        self.assertEqual(set(fields), set(devices.nb.STEADY_FIELDS))
        self.assertIsNone(fields["steady_avg_ms"])
        self.assertIsNone(fields["steady_loss_pct"])


class PingShapes(unittest.TestCase):
    """Both shapes are actually sent: the spaced pass cannot reuse the burst's command shape."""

    def test_the_spaced_pass_uses_the_quarter_second_interval(self):
        seen = []

        def fake(address, count, interval=1.0, **kwargs):
            seen.append((address, count, interval))
            return {"ok": True, "loss_pct": 0.0, "avg_ms": 1.0, "max_ms": 1.0}

        orig = devices.nb.icmp_echo
        devices.nb.icmp_echo = fake
        try:
            devices.ping("192.168.8.214", devices.STEADY_PINGS, devices.STEADY_INTERVAL_S)
        finally:
            devices.nb.icmp_echo = orig
        self.assertEqual(seen, [("192.168.8.214", devices.STEADY_PINGS, devices.STEADY_INTERVAL_S)])

    def test_the_burst_pass_defaults_to_one_second_apart(self):
        seen = []

        def fake(address, count, interval=1.0, **kwargs):
            seen.append((address, count, interval))
            return {"ok": True, "loss_pct": 0.0, "avg_ms": 1.0, "max_ms": 1.0}

        orig = devices.nb.icmp_echo
        devices.nb.icmp_echo = fake
        try:
            devices.ping("192.168.8.214")
        finally:
            devices.nb.icmp_echo = orig
        # 20 echoes, not 5: a 5-echo burst on a lossy link read "100% loss, no reply" whenever
        # all five landed in a drop spell (iPad-Rozalia, 56 of 60 runs, 2026-12-15) while the
        # spaced pass answered every time. A silent 20-echo burst is evidence, not a coin flip.
        self.assertEqual(devices.BURST_PINGS, 20)
        self.assertEqual(seen, [("192.168.8.214", devices.BURST_PINGS, 1.0)])

    def test_the_in_process_icmp_probe_answers_loopback(self):
        # An unprivileged ICMP datagram socket needs this gid inside net.ipv4.ping_group_range.
        # The production host allows it; a CI runner that leaves the kernel default (disabled)
        # gets PermissionError. Skip there rather than failing a kernel capability the test
        # does not control; the framing and parse path is covered without the kernel below.
        try:
            socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP).close()
        except OSError as exc:
            self.skipTest(f"unprivileged ICMP socket unavailable here: {exc}")
        res = devices.nb.icmp_echo("127.0.0.1", 2, 0.05)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["loss_pct"], 0.0)
        self.assertGreaterEqual(res["avg_ms"], 0.0)

    def test_icmp_echo_frames_requests_and_reads_echo_replies(self):
        """The in-process probe's packet framing and reply matching, without a kernel socket."""
        class FakeSocket:
            def __init__(self):
                self.sent = []
                self.replies = []

            def setblocking(self, flag):
                pass

            def sendto(self, packet, address):
                self.sent.append((packet, address))
                kind, code, _checksum, ident, seq = struct.unpack("!BBHHH", packet[:8])
                self.replies.append(struct.pack("!BBHHH", devices.nb.ICMP_ECHO_REPLY, 0,
                                                0, ident, seq) + packet[8:])

            def recvfrom(self, size):
                return self.replies.pop(0), ("127.0.0.1", 0)

            def close(self):
                pass

        fake = FakeSocket()
        orig_socket = devices.nb.socket.socket
        orig_select = devices.nb.select.select
        devices.nb.socket.socket = lambda *a, **k: fake
        devices.nb.select.select = lambda readers, *a, **k: (readers if fake.replies else [], [], [])
        try:
            res = devices.nb.icmp_echo("127.0.0.1", 2, 0.0)
        finally:
            devices.nb.socket.socket = orig_socket
            devices.nb.select.select = orig_select
        self.assertEqual([address for _, address in fake.sent], [("127.0.0.1", 0)] * 2)
        for packet, _ in fake.sent:
            kind, code, _checksum, ident, seq = struct.unpack("!BBHHH", packet[:8])
            self.assertEqual((kind, code), (devices.nb.ICMP_ECHO_REQUEST, 0))
            self.assertEqual(ident, devices.nb.os.getpid() & 0xFFFF)
        self.assertEqual(sorted(struct.unpack("!H", p[6:8])[0] for p, _ in fake.sent), [1, 2])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["loss_pct"], 0.0)

    def test_icmp_echo_reports_a_socket_it_cannot_open(self):
        orig_socket = devices.nb.socket.socket

        def refuse(*args, **kwargs):
            raise PermissionError("ping sockets disabled")

        devices.nb.socket.socket = refuse
        try:
            res = devices.nb.icmp_echo("127.0.0.1", 1, 0.0)
        finally:
            devices.nb.socket.socket = orig_socket
        self.assertFalse(res["ok"])
        self.assertIn("PermissionError", res["why"])


def row(ts, **devs):
    return {"ts": ts, "devices": devs}


class DeviceDetector(unittest.TestCase):
    def test_all_answering_is_green(self):
        rows = [row(NOW - 60, **{"iMac-Rozalia": {"ok": True, "avg_ms": 4.8, "loss_pct": 0.0}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("iMac-Rozalia", msg)

    def test_silent_device_is_unknown_not_green(self):
        rows = [row(NOW - 60, **{"iMac-Rozalia": {"ok": False, "why": "no reply"}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("iMac-Rozalia", msg)

    def test_device_off_wifi_is_named_as_such(self):
        """2026-12-02: iMac absent from the router's listing with ARP FAILED stays UNKNOWN,
        and the reason names leaving the Wi-Fi, not a LAN fault on our side."""
        rows = [row(NOW - 60, **{"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                  "neigh": "FAILED", "wifi": "ABSENT"}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("off the Wi-Fi (not listed by the router)", msg)
        self.assertNotIn("no ARP answer", msg)

    def test_associated_silent_device_says_still_on_wifi(self):
        """Associated on the router but no ARP answer: present and probably asleep, said once, in the
        detector's line as well as the window's."""
        rows = [row(NOW - 60, **{"iMac-Rozalia": {"ok": False, "why": "no reply",
                                                  "neigh": "FAILED", "wifi": "ASSOCIATED"}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("iMac-Rozalia not answering the LAN (no ARP answer), still on Wi-Fi", msg)
        self.assertNotIn("no reply (no reply)", msg)

    def test_silent_device_says_when_it_last_answered(self):
        rows = [row(NOW - 1200, **{"iMac-Rozalia": {"ok": True, "avg_ms": 4.8, "loss_pct": 0.0}}),
                row(NOW - 60, **{"iMac-Rozalia": {"ok": False, "why": "no reply"}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("iMac-Rozalia last answered", msg)
        self.assertIn("(20 min ago)", msg)

    def test_flap_inside_a_long_silence_keeps_the_outage_history(self):
        """One answered ping between two silent runs must not read as just-answered:
        the UNKNOWN line keeps each run's length (live 2026-12-15: iMac silent for
        two hours, one ok ping, silent again)."""
        fail = {"ok": False, "why": "no reply", "neigh": "FAILED", "wifi": "ASSOCIATED"}
        ok = {"ok": True, "avg_ms": 4.8, "loss_pct": 0.0}
        rows = [row(NOW - 7200, **{"iMac-Rozalia": dict(ok)})]
        rows += [row(NOW - 7000 + 180 * i, **{"iMac-Rozalia": dict(fail)}) for i in range(30)]
        rows += [row(NOW - 180, **{"iMac-Rozalia": dict(ok)}),
                 row(NOW - 60, **{"iMac-Rozalia": dict(fail)})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("silent in 2 runs over the last 24 h", msg)
        self.assertIn("longest 1.4 h", msg)
        self.assertIn("UNKNOWN not calm", msg)

    def test_silent_device_never_answered_says_nothing_extra(self):
        rows = [row(NOW - 60, **{"iMac-Rozalia": {"ok": False, "why": "no reply"}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertNotIn("last answered", msg)

    def test_no_rows_is_unknown(self):
        self.assertEqual(care.devices_state([], NOW)[0], 3)

    def test_stale_row_is_unknown(self):
        rows = [row(NOW - 1200, **{"iMac-Rozalia": {"ok": True, "avg_ms": 1.0, "loss_pct": 0.0}})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("min old", msg)

    def test_slow_device_is_green_not_red(self):
        rows = [row(NOW - 30, **{"iMac-Rozalia": {"ok": True, "avg_ms": 300.0, "loss_pct": 0.0}})]
        self.assertEqual(care.devices_state(rows, NOW)[0], 0)

    def test_newly_named_devices_are_judged_and_named(self):
        # iPad-Rozalia, Redmi-10 and the android phone joined DEVICES in the same change that
        # parallelised run(); a silent one must surface by name in the detector, not vanish.
        ok = {"ok": True, "avg_ms": 10.0, "loss_pct": 0.0,
              "steady_avg_ms": 9.0, "steady_loss_pct": 0.0, "steady_max_ms": 20.0}
        rows = [row(NOW - 60, **{"iMac-Rozalia": dict(ok), "iPad-Rozalia": dict(ok),
                                 "Redmi-10": {"ok": False, "why": "no reply"},
                                 "android-c8555260fe2d8f99": dict(ok)})]
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("Redmi-10", msg)

    def _lossy_rows(self, ipad_loss, peer_loss, runs=20):
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(runs):
            ipad = dict(ok, steady_loss_pct=ipad_loss)
            peer = dict(ok, steady_loss_pct=peer_loss)
            rows.append(row(NOW - (runs - i) * 180, **{"iPad-Rozalia": ipad, "iMac-Rozalia": peer}))
        return rows

    def test_sustained_device_loss_is_named_in_the_green_message(self):
        # Two days of 75% spaced loss on the iPad while the iMac read 0% stayed GREEN and unsaid.
        code, msg = care.devices_state(self._lossy_rows(75.0, 0.0), NOW)
        self.assertEqual(code, 0)
        self.assertIn("attention: iPad-Rozalia 75% median spaced loss", msg)
        self.assertIn("iMac-Rozalia 0%", msg)
        self.assertIn("the device drops echoes, not the network", msg)

    def test_loss_shared_with_peers_is_not_blamed_on_one_device(self):
        code, msg = care.devices_state(self._lossy_rows(80.0, 70.0), NOW)
        self.assertEqual(code, 0)
        self.assertIn("a shared band or uplink, not this device alone", msg)

    def test_short_or_mild_loss_gets_no_attention(self):
        self.assertNotIn("attention", care.devices_state(self._lossy_rows(75.0, 0.0, runs=5), NOW)[1])
        self.assertNotIn("attention", care.devices_state(self._lossy_rows(40.0, 0.0), NOW)[1])

    def _young_session_rows(self):
        """Clean history, then 8 readings (24 min) at 80%: too young for a 7 h median."""
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(60):  # 3 h of clean history, inside the 7 h median window
            rows.append(row(NOW - 12240 + i * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=0.0),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        for i in range(8):
            rows.append(row(NOW - 1440 + i * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=80.0),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        return rows, ok

    def test_young_open_loss_session_is_named_below_the_median_horizon(self):
        # 2026-12-22: the iPad read 70-93% spaced loss from 00:15Z, but clean readings from the
        # evening before pulled the 12 h median to 5% and the 7 h median was the only measure;
        # a session younger than that horizon has to be named on its own.
        rows, _ok = self._young_session_rows()
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("attention: iPad-Rozalia 80% median spaced loss", msg)
        self.assertIn("in an open loss session since at least", msg)
        self.assertIn("the device drops echoes, not the network", msg)

    def test_one_clean_reading_after_lossy_block_keeps_intermittent_attention(self):
        # The continuous session has ended, but 8 of the newest 12 spaced reads still lost
        # 70%+ echoes: one clean pass is oscillation, not recovery (live 2026-12-27 iPad).
        rows, ok = self._young_session_rows()
        rows.append(row(NOW - 30, **{"iPad-Rozalia": dict(ok, steady_loss_pct=0.0),
                                     "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("attention: iPad-Rozalia 80% median spaced loss in 8 of the last "
                      "12 spaced reads", msg)
        self.assertIn("the device drops echoes, not the network", msg)

    def test_recovered_device_clears_intermittent_attention(self):
        # A full clean window (12 spaced reads, 36 min) after the lossy block is recovery.
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(8):  # a short lossy block ...
            rows.append(row(NOW - (20 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=80.0),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        for i in range(12):  # ... followed by a full clean window up to now
            rows.append(row(NOW - (11 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=0.0),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        self.assertNotIn("attention", care.devices_state(rows, NOW)[1])

    def test_alternating_clean_and_lossy_passes_are_named(self):
        # Alternating 80%/0% every ~3 min (live 2026-12-27 05-06Z): the 7 h median is 0 and
        # the trailing session never reaches 6, yet the device loses most echoes half the
        # time; the intermittent share names it.
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(24):
            loss = 80.0 if i % 2 else 0.0
            rows.append(row(NOW - (24 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=loss),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("attention: iPad-Rozalia 80% median spaced loss in 6 of the last "
                      "12 spaced reads", msg)
        self.assertIn("the device drops echoes, not the network", msg)

    def test_oscillation_with_50_to_69_percent_passes_stays_named(self):
        # Live 2026-12-27 07:09Z: the iPad's newest 12 spaced reads held five >=70% and three
        # at 50-67.5% (8 lossy of 12); the exact 6-of-12-at-70 boundary dropped the clause
        # while every other pass still lost half its echoes.
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(60):  # 3 h of clean history keeps the 7 h median at 0
            rows.append(row(NOW - (72 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=0.0),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        pattern = [70.0, 0.0, 67.5, 75.0, 0.0, 67.5, 2.5, 92.5, 72.5, 0.0, 75.0, 50.0]
        for i, loss in enumerate(pattern):
            rows.append(row(NOW - (12 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=loss),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 0)
        self.assertIn("attention: iPad-Rozalia 71% median spaced loss in 8 of the last "
                      "12 spaced reads", msg)
        self.assertIn("the device drops echoes, not the network", msg)

    def test_sparse_loss_below_half_the_window_gets_no_attention(self):
        # Four high-loss passes in the newest 12 (one third) is a bad stretch, not an
        # oscillating device: no attention from the intermittent measure.
        ok = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0, "steady_avg_ms": 5.0,
              "steady_max_ms": 9.0}
        rows = []
        for i in range(24):
            loss = 80.0 if i >= 20 else 0.0
            rows.append(row(NOW - (24 - i) * 180, **{
                "iPad-Rozalia": dict(ok, steady_loss_pct=loss),
                "iMac-Rozalia": dict(ok, steady_loss_pct=0.0)}))
        self.assertNotIn("attention", care.devices_state(rows, NOW)[1])

    def test_open_loss_session_is_named_while_another_device_is_silent(self):
        # 2026-12-22: iMac-Rozalia asleep must not hide the iPad's open 80% spaced-loss
        rows, _ok = self._young_session_rows()
        rows.append(row(NOW - 30, **{"iPad-Rozalia": dict(_ok, steady_loss_pct=80.0),
                                     "iMac-Rozalia": {"ok": False, "why": "no reply",
                                                      "neigh": "FAILED", "wifi": "ASSOCIATED"}}))
        code, msg = care.devices_state(rows, NOW)
        self.assertEqual(code, 3)
        self.assertIn("iMac-Rozalia not answering the LAN (no ARP answer), still on Wi-Fi", msg)
        self.assertIn("attention: iPad-Rozalia 80% median spaced loss", msg)
        self.assertIn("in an open loss session since at least", msg)

    def test_run_records_every_named_device_even_when_one_times_out(self):
        import tempfile
        import time as _time

        def slow_ping(address, *a, **k):
            if address == "192.168.8.203":  # Redmi-10 goes silent and slow
                _time.sleep(2)
            return {"ok": True, "avg_ms": 1.0, "loss_pct": 0.0}

        original_ping, original_deadline = devices.ping, devices.RUN_DEADLINE_S
        original_wifi = devices.wifi_state
        devices.ping, devices.wifi_state = slow_ping, lambda *a, **k: "ASSOCIATED"
        devices.RUN_DEADLINE_S = 0.5
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = devices.run(Path(tmp), now=NOW)
        finally:
            devices.ping, devices.wifi_state = original_ping, original_wifi
            devices.RUN_DEADLINE_S = original_deadline
        self.assertEqual(set(out["devices"]), {n for n, _, _ in devices.DEVICES})
        # The deadline is one device's, not the run's: the three fast devices answered inside it...
        fast = {n: r for n, r in out["devices"].items() if n != "Redmi-10"}
        self.assertTrue(all(r["ok"] for r in fast.values()), fast)
        # ...and the silent one is the only failed row, recorded with its reason, never dropped.
        self.assertFalse(out["devices"]["Redmi-10"]["ok"])
        self.assertIn("ping did not finish", out["devices"]["Redmi-10"]["why"])

    def test_run_with_a_past_now_still_probes_every_device(self):
        """A caller-supplied clock is not a deadline.

        run() measured its per-device timeout as RUN_DEADLINE_S minus the real
        clock's distance from ``now``; a ``now`` hours old clamped it to 0 and
        healthy probes were recorded as timeouts without running (2026-12-19).
        """
        import tempfile

        seen = []

        def instant_ping(address, *a, **k):
            seen.append(address)
            return {"ok": True, "avg_ms": 1.0, "loss_pct": 0.0}

        original_ping, original_wifi = devices.ping, devices.wifi_state
        original_neigh = devices.neighbour_state
        devices.ping, devices.wifi_state = instant_ping, lambda *a, **k: "ASSOCIATED"
        # The table is the host's live state; pin it so this test reads the listed addresses, not the iPad's rotation.
        devices.neighbour_state = lambda address, *a, **k: "REACHABLE"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out = devices.run(Path(tmp), now=NOW - 6 * 3600)
        finally:
            devices.ping, devices.wifi_state = original_ping, original_wifi
            devices.neighbour_state = original_neigh
        self.assertEqual(set(seen), {address for _, address, _ in devices.DEVICES})
        self.assertTrue(all(r["ok"] for r in out["devices"].values()),
                        {n: r for n, r in out["devices"].items() if not r["ok"]})


class NeighbourStateTest(unittest.TestCase):
    """The IPv4 neighbour entry tells 'left the Wi-Fi' (FAILED) from 'associated, silent to ping'."""

    class _Out:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    def test_failed_neighbour_is_reported(self):
        run = lambda *a, **k: self._Out("192.168.8.214 dev enp42s0 FAILED \n")
        self.assertEqual(devices.neighbour_state("192.168.8.214", run), "FAILED")

    def test_empty_table_is_unknown_not_failed(self):
        run = lambda *a, **k: self._Out("")
        self.assertEqual(devices.neighbour_state("192.168.8.214", run), "UNKNOWN")

    def test_unreadable_table_is_unknown(self):
        run = lambda *a, **k: self._Out("", 1)
        self.assertEqual(devices.neighbour_state("192.168.8.214", run), "UNKNOWN")

    def test_reachable_neighbour(self):
        run = lambda *a, **k: self._Out("192.168.8.214 dev enp42s0 lladdr 7c:c3:a1:a5:20:d7 REACHABLE\n")
        self.assertEqual(devices.neighbour_state("192.168.8.214", run), "REACHABLE")


class WifiStateTests(unittest.TestCase):
    """The router's newest client list says whether a silent device is still on Wi-Fi."""

    NOW = 1_800_000_000.0

    def _home(self, text):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "network").mkdir()
        if text is not None:
            (tmp / "network" / "router.jsonl").write_text(text)
        return tmp

    def _row(self, clients, ts=None, ok=True):
        import json
        return json.dumps({"ts": self.NOW if ts is None else ts, "ok": ok, "clients": clients}) + "\n"

    def _state(self, text, name="iMac-Rozalia"):
        return devices.wifi_state(self._home(text), name, now=self.NOW)

    def test_associated_client_is_associated(self):
        self.assertEqual(self._state(self._row([{"name": "iMac-Rozalia"}])), "ASSOCIATED")

    def test_missing_client_is_absent(self):
        self.assertEqual(self._state(self._row([{"name": "iPhone"}])), "ABSENT")

    def test_router_short_hostname_matches_label_first_word(self):
        # Live 2026-12-24: the iPad's lease hostname is "iPad" while the device label is
        # "iPad-Rozalia"; after a private-MAC rotation the client id changes too.
        self.assertEqual(self._state(self._row([{"id": "43482634", "name": "iPad"}]),
                                     name="iPad-Rozalia"), "ASSOCIATED")

    def test_short_hostname_does_not_match_a_different_label(self):
        self.assertEqual(self._state(self._row([{"name": "iPad"}]), name="iPhone-Rozalia"), "ABSENT")

    def test_client_name_match_ignores_case_and_punctuation(self):
        self.assertEqual(self._state(self._row([{"name": "imac-rozalia"}])), "ASSOCIATED")
        self.assertEqual(self._state(self._row([{"name": "iMac Rozalia"}])), "ASSOCIATED")

    def test_no_router_reading_is_unknown_not_absent(self):
        self.assertEqual(self._state(None), "UNKNOWN")

    def test_stale_router_reading_is_unknown_not_associated(self):
        stale = self._row([{"name": "iMac-Rozalia"}], ts=self.NOW - devices.ROUTER_STALE_S - 1)
        self.assertEqual(self._state(stale), "UNKNOWN")

    def test_failed_router_read_is_unknown(self):
        self.assertEqual(self._state(self._row([{"name": "iMac-Rozalia"}], ok=False)), "UNKNOWN")

    def test_skipped_poll_does_not_hide_the_previous_successful_read(self):
        # A self-limit skip writes ok=False with no clients; the poll just before listed the device.
        text = (self._row([{"name": "iMac-Rozalia"}], ts=self.NOW - 120)
                + self._row(None, ok=False))
        self.assertEqual(self._state(text), "ASSOCIATED")

    def test_skipped_poll_does_not_make_a_listed_absent_device_look_unknown(self):
        text = self._row([{"name": "iPhone"}], ts=self.NOW - 120) + self._row(None, ok=False)
        self.assertEqual(self._state(text), "ABSENT")

    def test_skipped_poll_does_not_revive_a_stale_success(self):
        text = (self._row([{"name": "iMac-Rozalia"}], ts=self.NOW - devices.ROUTER_STALE_S - 120)
                + self._row(None, ok=False))
        self.assertEqual(self._state(text), "UNKNOWN")

    def test_newest_successful_row_decides_not_an_older_fresh_one(self):
        text = self._row([{"name": "iMac-Rozalia"}], ts=self.NOW - 600) + self._row([{"name": "iPhone"}])
        self.assertEqual(self._state(text), "ABSENT")


if __name__ == "__main__":
    unittest.main()


class WifiByMac(unittest.TestCase):
    """A renamed client still reads ASSOCIATED through its MAC's router id; a stranger reads ABSENT."""

    MAC = "7C:C3:A1:A5:20:D7"

    def _home(self, clients, ts):
        import json
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / "network").mkdir()
        (home / "network" / "router.jsonl").write_text(
            json.dumps({"ts": ts, "ok": True, "clients": clients}) + "\n")
        return home

    def test_renamed_device_matches_by_mac_id(self):
        home = self._home([{"id": devices.network_router.client_id(self.MAC), "name": "Mac-mini"}], NOW)
        self.assertEqual(devices.wifi_state(home, "iMac-Rozalia", self.MAC, now=NOW), "ASSOCIATED")

    def test_absent_device_is_absent(self):
        home = self._home([{"id": "00000000", "name": "stranger"}], NOW)
        self.assertEqual(devices.wifi_state(home, "iMac-Rozalia", self.MAC, now=NOW), "ABSENT")


class RadioPlace(unittest.TestCase):
    """The band and signal behind an association: named when the router read is fresh, UNKNOWN when not."""

    MAC = "2A:D9:79:2A:70:D3"

    def _home(self, clients, ts, ok=True):
        import json
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / "network").mkdir()
        (home / "network" / "router.jsonl").write_text(
            json.dumps({"ts": ts, "ok": ok, "clients": clients}) + "\n")
        return home

    def test_band_and_signal_by_mac(self):
        home = self._home([{"id": devices.network_router.client_id(self.MAC), "name": "iPad",
                            "band": "2.4", "dbm": -24}], NOW)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", self.MAC, now=NOW), "2.4 GHz -24 dBm")

    def test_band_and_signal_by_short_router_hostname(self):
        home = self._home([{"id": "43482634", "name": "iPad", "band": "2.4", "dbm": -35}], NOW)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "2.4 GHz -35 dBm")

    def test_client_without_a_band_is_unknown_not_guessed(self):
        home = self._home([{"name": "iPad-Rozalia"}], NOW)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "UNKNOWN")

    def test_stale_router_read_is_unknown(self):
        home = self._home([{"name": "iPad-Rozalia", "band": "5", "dbm": -40}],
                          NOW - devices.ROUTER_STALE_S - 1)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "UNKNOWN")

    def test_device_not_listed_is_absent(self):
        home = self._home([{"name": "iPhone", "band": "5", "dbm": -40}], NOW)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "ABSENT")

    def test_read_a_moment_ahead_of_our_clock_is_still_fresh(self):
        # Live 2026-12-15 13:11Z: the producer stamped its row 2 s after this process's now,
        # and every device read wifi UNKNOWN for one run though the router listed all four.
        home = self._home([{"name": "iPad-Rozalia", "band": "2.4", "dbm": -28}], NOW + 2)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "2.4 GHz -28 dBm")
        self.assertEqual(devices.wifi_state(home, "iPad-Rozalia", now=NOW), "ASSOCIATED")

    def test_read_far_in_the_future_is_untrusted(self):
        # Beyond the same bound the clock, not the read, is what is wrong: do not explain a
        # device with a row that claims to be from hours ahead.
        home = self._home([{"name": "iPad-Rozalia", "band": "2.4", "dbm": -28}],
                          NOW + devices.ROUTER_STALE_S + 1)
        self.assertEqual(devices.radio_place(home, "iPad-Rozalia", now=NOW), "UNKNOWN")
        self.assertEqual(devices.wifi_state(home, "iPad-Rozalia", now=NOW), "UNKNOWN")


class TcpFallback(unittest.TestCase):
    """A device that answers TCP but drops ICMP is reachable, never dead (iPad-Rozalia, 2026-12-15)."""

    SILENT_BOTH = {"ok": False, "why": "no reply", "steady_avg_ms": None,
                   "steady_loss_pct": None, "steady_max_ms": None}

    def _with_socket(self, cls):
        orig = devices.socket.socket
        devices.socket.socket = cls
        try:
            return devices.tcp_alive("192.0.2.1")
        finally:
            devices.socket.socket = orig

    def test_refused_connect_is_alive(self):
        import socket as _socket

        class Refused(_socket.socket):
            def connect(self, address):
                raise ConnectionRefusedError

        self.assertTrue(self._with_socket(Refused))

    def test_timeout_is_not_alive(self):
        import socket as _socket

        class Slow(_socket.socket):
            def connect(self, address):
                raise _socket.timeout()

        self.assertFalse(self._with_socket(Slow))

    def test_a_tcp_alive_silence_is_named_reachable_not_dead(self):
        res = dict(self.SILENT_BOTH, tcp_alive=True, neigh="REACHABLE", wifi="ASSOCIATED")
        self.assertEqual(devices.nb.device_ping_plain_problem(res),
                         "reachable, but not answering ICMP, still on Wi-Fi")

    def test_silence_without_the_fallback_keeps_its_old_words(self):
        res = dict(self.SILENT_BOTH, neigh="REACHABLE", wifi="ASSOCIATED")
        self.assertEqual(devices.nb.device_ping_plain_problem(res), "no reply, still on Wi-Fi")

    def test_the_fallback_runs_only_when_both_passes_are_silent(self):
        calls = []
        orig = (devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place)
        devices.ping = lambda address, *a, **k: {"ok": True, "avg_ms": 1.0, "loss_pct": 0.0}
        devices.tcp_alive = lambda address, *a, **k: calls.append(address) or True
        devices.wifi_state = lambda *a, **k: "ASSOCIATED"
        devices.radio_place = lambda *a, **k: "UNKNOWN"
        try:
            devices._probe_device(Path("."), "iMac-Rozalia", "192.0.2.1", None, NOW)
        finally:
            devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place = orig
        self.assertEqual(calls, [])

    def test_the_fallback_answer_is_recorded_on_a_silent_row(self):
        orig = (devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place)
        devices.ping = lambda address, *a, **k: dict(self.SILENT_BOTH)
        devices.tcp_alive = lambda address, *a, **k: True
        devices.wifi_state = lambda *a, **k: "ASSOCIATED"
        devices.radio_place = lambda *a, **k: "UNKNOWN"
        try:
            out = devices._probe_device(Path("."), "iPad-Rozalia", "192.0.2.1", None, NOW)
        finally:
            devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place = orig
        self.assertIs(out.get("tcp_alive"), True)


class SleepLookbackRetention(unittest.TestCase):
    """The sleep phrase learns from prior days, so the producer must not prune them away."""

    NAME = "iMac-Rozalia"
    DAY = 1_797_811_200.0  # 2026-12-21T00:00:00Z

    def _row(self, ts, ok):
        dev = {"ok": True, "avg_ms": 5.0, "loss_pct": 0.0} if ok else {"ok": False, "why": "no reply"}
        return {"ts": ts, "devices": {self.NAME: dev}}

    def test_retention_covers_the_sleep_lookback(self):
        now = self.DAY + 5 * 3600
        rows = [
            self._row(now - 7 * 86400 - 3600, True),
            self._row(now - (devices.nb.SLEEP_LOOKBACK_DAYS + 1) * 86400 - 1, True),
        ]
        kept = devices.prune_rows(rows, now)
        self.assertEqual([r["ts"] for r in kept], [rows[0]["ts"]])

    def test_sleep_phrase_survives_the_producers_prune(self):
        # 2026-12-21: devices.jsonl kept 2 days while device_sleep_pattern learned from up to
        # 7 complete UTC days, so the usual awake band lost its history and the window/signal
        # dropped "looks asleep (answers 04 to 21Z); silent at 05Z past its usual wake hour".
        # The two newest prior days start at 06Z (like the live log starting mid-day), so with
        # only those two kept no two off hours remain and the phrase vanishes; the older five
        # days carry the usual 04-21Z awake band.
        now = self.DAY + 5 * 3600 + 600
        rows = []
        for d in range(devices.nb.SLEEP_LOOKBACK_DAYS, 0, -1):
            base = self.DAY - d * 86400
            start = 6 if d <= 2 else 0
            for h in range(start, 24):
                for m in range(0, 60, 5):
                    rows.append(self._row(base + h * 3600 + m * 60, 4 <= h <= 21))
        for m in range(63):  # today 00:00-05:10Z, silent since the nightly sleep
            rows.append(self._row(self.DAY + m * 300, False))
        kept = devices.prune_rows(rows, now)
        phrase = devices.nb.device_sleep_pattern(kept, self.NAME, now)
        self.assertIn("looks asleep (answers 04 to 21Z)", phrase)
        self.assertIn("silent at 05Z past its usual wake hour", phrase)


class RotatedAddress(unittest.TestCase):
    """The probe pings the address the kernel holds live, so an iPad that rotated back is not read as silent."""

    NAME = "iPad-Rozalia"
    STALE = "192.168.8.235"
    LIVE = "192.168.8.201"

    def _probe(self, table):
        seen = {"ping": [], "tcp": [], "wifi_mac": []}
        orig = (devices.neighbour_state, devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place)
        devices.neighbour_state = lambda address, *a, **k: table.get(address, "UNKNOWN")
        devices.ping = lambda address, *a, **k: seen["ping"].append(address) or {"ok": True, "avg_ms": 2.0, "loss_pct": 0.0}
        devices.tcp_alive = lambda address, *a, **k: seen["tcp"].append(address) or True
        devices.wifi_state = lambda home, name, mac=None, **k: seen["wifi_mac"].append(mac) or "ASSOCIATED"
        devices.radio_place = lambda *a, **k: "UNKNOWN"
        try:
            out = devices._probe_device(Path("."), self.NAME, self.STALE, "2A:D9:79:2A:70:D3", NOW)
        finally:
            (devices.neighbour_state, devices.ping, devices.tcp_alive, devices.wifi_state, devices.radio_place) = orig
        return out, seen

    def test_a_rotated_back_device_is_pinged_at_its_live_address(self):
        out, seen = self._probe({self.STALE: "FAILED", self.LIVE: "REACHABLE"})
        self.assertTrue(seen["ping"] and set(seen["ping"]) == {self.LIVE}, seen)
        self.assertEqual(seen["wifi_mac"], ["6C:4A:85:D4:CA:1E"])
        self.assertEqual(out["neigh"], "REACHABLE")

    def test_the_listed_address_is_kept_when_no_candidate_is_live(self):
        out, seen = self._probe({self.STALE: "FAILED"})
        self.assertEqual(set(seen["ping"]), {self.STALE})
        self.assertEqual(seen["wifi_mac"], ["2A:D9:79:2A:70:D3"])

    def test_a_single_address_device_never_changes(self):
        orig = devices.neighbour_state
        devices.neighbour_state = lambda address, *a, **k: "FAILED"
        try:
            got = devices.live_address("Redmi-10", "192.168.8.203", "CA:DC:F3:77:04:53")
        finally:
            devices.neighbour_state = orig
        self.assertEqual(got, ("192.168.8.203", "CA:DC:F3:77:04:53"))


class LeaseAddress(unittest.TestCase):
    """The router's lease for the device's hostname finds a rotated iPad; a stale router read finds nothing."""

    NAME = "iPad-Rozalia"
    LISTED = "192.168.8.235"
    LEASED = "192.168.8.240"

    def _home(self, ts, leases):
        import json
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / "network").mkdir()
        (home / "network" / "router.jsonl").write_text(
            json.dumps({"ts": ts, "ok": True, "clients": [], "leases": leases}) + "\n")
        return home

    LEASES = [{"ip": "192.168.8.240", "host": "iPad", "id": "aaaaaaaa"},
              {"ip": "192.168.8.203", "host": "Redmi-10", "id": "bbbbbbbb"}]

    def test_the_lease_for_the_hostname_is_found(self):
        home = self._home(NOW, self.LEASES)
        self.assertEqual(devices.lease_address(home, self.NAME, now=NOW), self.LEASED)
        self.assertEqual(devices.lease_address(home, "Redmi-10", now=NOW), "192.168.8.203")

    def test_a_stale_router_read_gives_no_lease(self):
        home = self._home(NOW - 3600, self.LEASES)
        self.assertIsNone(devices.lease_address(home, self.NAME, now=NOW))

    def test_an_unknown_host_gives_no_lease(self):
        home = self._home(NOW, [{"ip": "192.168.8.99", "host": "stranger", "id": "cccccccc"}])
        self.assertIsNone(devices.lease_address(home, self.NAME, now=NOW))

    def test_a_live_lease_address_is_tried_before_the_listed_one(self):
        orig = devices.neighbour_state
        devices.neighbour_state = lambda address, *a, **k: {self.LEASED: "REACHABLE", self.LISTED: "REACHABLE"}.get(address, "FAILED")
        try:
            got = devices.live_address(self.NAME, self.LISTED, "2A:D9:79:2A:70:D3", lease_ip=self.LEASED)
        finally:
            devices.neighbour_state = orig
        self.assertEqual(got, (self.LEASED, None))

    def test_a_dead_lease_address_falls_back_to_the_listed_one(self):
        orig = devices.neighbour_state
        devices.neighbour_state = lambda address, *a, **k: "REACHABLE" if address == self.LISTED else "FAILED"
        try:
            got = devices.live_address(self.NAME, self.LISTED, "2A:D9:79:2A:70:D3", lease_ip=self.LEASED)
        finally:
            devices.neighbour_state = orig
        self.assertEqual(got, (self.LISTED, "2A:D9:79:2A:70:D3"))

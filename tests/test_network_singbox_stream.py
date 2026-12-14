import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import network_singbox_stream as ns  # noqa: E402


class StreamTest(unittest.TestCase):
    def test_msk_stamp_becomes_utc(self):
        out = ns.to_utc_line("Fri Nov 27 16:22:10 2026 daemon.err sing-box[1]: x")
        self.assertTrue(out.startswith("2026-11-27T13:22:10Z Fri Nov 27 16:22:10 2026"))

    def test_unstamped_line_is_skipped(self):
        self.assertIsNone(ns.to_utc_line("garbage"))

    def test_prune_drops_lines_past_retention_and_keeps_unstamped_ones(self):
        # The log grew unbounded (32.6 MB, 161,912 lines by 2026-12-14) and every run read it
        # whole. A line past retention goes; a line with no readable stamp is kept, never
        # silently dropped, and a second prune changes nothing.
        import datetime as dt
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "log"
            now = dt.datetime(2026, 12, 14, 7, tzinfo=dt.timezone.utc).timestamp()
            p.write_text("2026-12-10T00:00:00Z old\n2026-12-14T06:59:00Z new\nno stamp\n")
            self.assertEqual(ns.prune(p, now), 2)
            self.assertEqual(p.read_text(), "2026-12-14T06:59:00Z new\nno stamp\n")
            self.assertEqual(ns.prune(p, now), 2)

    def test_prune_keeps_malformed_variant_stamps_and_the_cutoff_line(self):
        # diskbee on article 5251057: a non-padded hour shifts every field one
        # place left and an offset stamp puts '+' where 'Z' would be, so neither
        # is fixed-width shaped and prune must keep both (kept, never dropped);
        # stamp == cutoff is not < cutoff, so the boundary line is kept too.
        import datetime as dt
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "log"
            now = dt.datetime(2026, 12, 14, 7, 0, 0, tzinfo=dt.timezone.utc).timestamp()
            cutoff = dt.datetime.fromtimestamp(now - ns.RETENTION_S, dt.timezone.utc)
            at_cutoff = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
            before = (cutoff - dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            after = (cutoff + dt.timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            p.write_text(
                f"{before} old\n"
                f"{at_cutoff} boundary\n"
                f"{after} new\n"
                "2026-12-13T1:02:03Z non-padded hour\n"
                "2026-12-13T00:31:13+00:00 offset stamp\n"
                "no stamp\n")
            kept = ns.prune(p, now)
            text = p.read_text()
            self.assertNotIn(" old\n", text)
            self.assertIn(f"{at_cutoff} boundary\n", text)
            self.assertIn(f"{after} new\n", text)
            self.assertIn("2026-12-13T1:02:03Z non-padded hour\n", text)
            self.assertIn("2026-12-13T00:31:13+00:00 offset stamp\n", text)
            self.assertIn("no stamp\n", text)
            self.assertEqual(kept, 5)

    def test_dedupe_and_failure_status(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            body = "Fri Nov 27 16:22:10 2026 daemon.err sing-box[1]: ERROR[2] x\n"
            fake = mock.Mock(returncode=0, stdout=body, stderr="")
            with mock.patch.object(ns.subprocess, "run", return_value=fake):
                st1 = ns.collect(home, now=0)
                st2 = ns.collect(home, now=60)
            self.assertEqual(st1["added_last_run"], 1)
            self.assertEqual(st2["added_last_run"], 0)
            self.assertEqual((home / ns.STREAM_NAME).read_text().count("sing-box"), 1)
            bad = mock.Mock(returncode=255, stdout="", stderr="no route")
            with mock.patch.object(ns.subprocess, "run", return_value=bad):
                st3 = ns.collect(home, now=120)
            self.assertFalse(st3["ok"])
            self.assertEqual(st3["last_success"], st2["last_success"])
            self.assertEqual(json.loads((home / ns.STATUS_NAME).read_text())["ok"], False)

    def _run_remote(self, logread_body, logread_exit):
        """Run the real REMOTE string under sh with a fake logread on PATH (the router's shell is sh)."""
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "logread"
            fake.write_text(f"#!/bin/sh\nprintf '%s' '{logread_body}'\nexit {logread_exit}\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH=f"{d}:{os.environ['PATH']}")
            return subprocess.run(["sh", "-c", ns.REMOTE], capture_output=True, text=True, env=env)

    def test_failed_logread_is_nonzero_even_with_empty_output(self):
        r = self._run_remote("", 1)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_successful_logread_with_no_sing_box_lines_is_zero(self):
        r = self._run_remote("Fri Nov 27 16:22:10 2026 daemon.info dnsmasq: x", 0)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_sing_box_lines_pass_through(self):
        r = self._run_remote("Fri Nov 27 16:22:10 2026 daemon.err sing-box[1]: ERROR[2] x", 0)
        self.assertEqual(r.returncode, 0)
        self.assertIn("sing-box[1]", r.stdout)


if __name__ == "__main__":
    unittest.main()

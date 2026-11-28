import calendar
import importlib.util
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hlrs", ROOT / "checks" / "human-line-reached-steward.py")
hlrs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hlrs)

NOW = calendar.timegm(time.strptime("2026-11-28T18:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
OLD = "2026-11-28T17:40:00Z"   # 20 min before NOW: past the limit
RECENT = "2026-11-28T17:59:00Z"  # 1 min before NOW: not judged yet


def completed(stdout, code=0, stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=stdout, stderr=stderr)


def inbox(*entries):
    """entries: (seq, source, body) rendered like `mishe wall show --owner steward`."""
    out = ["YOUR WALL (x)", "# Steward wall", ""]
    for seq, source, body in entries:
        out.append(f"{seq} {source}: [dm] to=steward")
        out.append(body)
    return "\n".join(out) + "\n"


class HumanLineReachedStewardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.log = self.tmp / "voice-in.log"

    def write_log(self, *lines):
        self.log.write_text("".join(f"{s}  {k}  {t}\n" for s, k, t in lines))

    def run_check(self, show_text=None, code=0, lines=None, runner=None):
        if lines is not None:
            self.write_log(*lines)
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            if runner:
                return runner(cmd, **kw)
            return completed(show_text or "", code)

        rc = hlrs.main(["--log", str(self.log)], now=NOW, mishe_bin="/fake/mishe", runner=fake)
        return rc, calls

    def test_no_judged_line_is_green_without_reading_inbox(self):
        rc, calls = self.run_check(show_text="", lines=[(RECENT, "TEXT", "hi")])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])

    def test_line_addressed_to_steward_is_green(self):
        show = inbox(("305900", "operator", f"[human TEXT {OLD}] ok, do it"))
        rc, _ = self.run_check(show_text=show, lines=[(OLD, "TEXT", "ok, do it")])
        self.assertEqual(rc, 0)

    def test_relayed_line_with_no_inbox_entry_is_red(self):
        # Controlled failure: the relay wrote the line to a non-mind, so steward's inbox
        # holds only unrelated DMs. The check must go RED, not GREEN.
        show = inbox(("305901", "genome", "some other dm"))
        rc, _ = self.run_check(show_text=show, lines=[(OLD, "VOICE", "hello")])
        self.assertEqual(rc, 2)

    def test_marker_not_directly_after_dm_header_does_not_count(self):
        show = inbox(("305902", "genome", f"quoted [human TEXT {OLD}] inside a wall paragraph"))
        rc, _ = self.run_check(show_text=show, lines=[(OLD, "TEXT", "x")])
        self.assertEqual(rc, 2)

    def test_full_window_with_missing_line_is_unknown(self):
        entries = [(f"30590{i}", "genome", "dm") for i in range(12)]
        rc, _ = self.run_check(show_text=inbox(*entries), lines=[(OLD, "TEXT", "x")])
        self.assertEqual(rc, 3)

    def test_wall_show_failure_is_unknown(self):
        rc, _ = self.run_check(show_text="", code=1, lines=[(OLD, "TEXT", "x")])
        self.assertEqual(rc, 3)

    def test_wall_show_timeout_is_unknown(self):
        def boom(cmd, **kw):
            raise subprocess.TimeoutExpired(cmd, 60)
        rc, _ = self.run_check(lines=[(OLD, "TEXT", "x")], runner=boom)
        self.assertEqual(rc, 3)

    def test_unreadable_log_is_unknown(self):
        rc = hlrs.main(["--log", str(self.tmp / "missing.log")], now=NOW, mishe_bin="/fake/mishe",
                       runner=lambda *a, **k: completed(""))
        self.assertEqual(rc, 3)

    def test_old_lines_outside_window_are_not_judged(self):
        rc, calls = self.run_check(show_text="", lines=[("2026-11-27T13:51:13Z", "VOICE", "old")])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

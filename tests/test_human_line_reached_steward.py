import calendar
import importlib.util
import shutil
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
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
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

        rc = hlrs.main(["--log", str(self.log)], now=NOW, mishe_bin="/fake/mishe", runner=fake,
                       voice_probe=lambda: "active")
        return rc, calls

    def test_inactive_voice_rx_is_red_even_with_no_lines(self):
        rc = hlrs.main(["--log", str(self.log)], now=NOW, mishe_bin="/fake/mishe",
                       runner=lambda *a, **k: self.fail("no inbox read"), voice_probe=lambda: "inactive")
        self.assertEqual(rc, 2)

    def test_unreadable_voice_rx_state_is_unknown(self):
        rc = hlrs.main(["--log", str(self.log)], now=NOW, mishe_bin="/fake/mishe",
                       runner=lambda *a, **k: self.fail("no inbox read"), voice_probe=lambda: None)
        self.assertEqual(rc, 3)

    def test_voice_state_probe_failure_is_none(self):
        def boom(cmd, **kw):
            raise OSError("no systemctl")
        self.assertIsNone(hlrs.voice_rx_state(runner=boom))

    def test_voice_state_reads_active(self):
        def ok(cmd, **kw):
            return completed("active\n")
        self.assertEqual(hlrs.voice_rx_state(runner=ok), "active")

    def test_no_judged_line_is_green_without_reading_inbox(self):
        rc, calls = self.run_check(show_text="", lines=[(RECENT, "TEXT", "hi")])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])

    def test_line_addressed_to_steward_is_green(self):
        show = inbox(("305900", "operator", f"[human TEXT {OLD}] ok, do it"))
        rc, _ = self.run_check(show_text=show, lines=[(OLD, "TEXT", "ok, do it")])
        self.assertEqual(rc, 0)

    def test_one_addressed_line_cannot_cover_two_received_at_the_same_time(self):
        show = inbox(("305900", "operator", f"[human TEXT {OLD}] first"))
        for second in ("second", "first"):
            with self.subTest(second=second):
                rc, _ = self.run_check(show_text=show, lines=[(OLD, "TEXT", "first"),
                                                               (OLD, "TEXT", second)])
                self.assertEqual(rc, 2)

    def test_recent_chat_repeat_does_not_count_as_a_second_addressed_line(self):
        entry = ("305900", "operator", f"[human TEXT {OLD}] same")
        show = inbox(entry) + "RECENT CHAT\n" + inbox(entry)
        rc, _ = self.run_check(show_text=show, lines=[(OLD, "TEXT", "same")] * 2)
        self.assertEqual(rc, 2)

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

    def run_full_window(self, tape_text, lines):
        entries = [(f"30590{i}", "genome", "dm") for i in range(12)]
        self.write_log(*lines)
        tape = self.tmp / "chat.log"
        tape.write_text(tape_text)
        calls = []

        def fake(cmd, **kw):
            calls.append(cmd)
            return completed(inbox(*entries), 0)

        return hlrs.main(["--log", str(self.log), "--tape", str(tape)], now=NOW,
                         mishe_bin="/fake/mishe", runner=fake, voice_probe=lambda: "active")

    def test_full_window_with_missing_line_and_no_tape_coverage_is_unknown(self):
        # Tape tail starts after the missing line, so absence is not provable.
        tape = "v1 1 2026-11-28T17:50:00.000000Z steward ::\n    | [dm] to=steward\n    | [human TEXT 2026-11-28T17:45:00Z] other\n"
        self.assertEqual(self.run_full_window(tape, [(OLD, "TEXT", "x")]), 3)

    def test_full_window_tape_reaching_back_and_missing_line_is_red(self):
        tape = ("v1 1 2026-11-28T17:30:00.000000Z genome ::\n    | some dm\n"
                "v1 2 2026-11-28T17:35:00.000000Z genome ::\n    | ordinary\n")
        self.assertEqual(self.run_full_window(tape, [(OLD, "TEXT", "x")]), 2)

    def test_full_window_tape_with_marker_after_steward_header_is_green(self):
        tape = ("v1 1 2026-11-28T17:30:00.000000Z operator ::\n    | [dm] to=steward\n"
                f"    | [human TEXT {OLD}] x\n")
        self.assertEqual(self.run_full_window(tape, [(OLD, "TEXT", "x")]), 0)

    def test_full_window_tape_accounts_for_each_line_at_the_same_time(self):
        tape = ("v1 1 2026-11-28T17:30:00.000000Z operator ::\n    | history\n"
                "v1 2 2026-11-28T17:45:00.000000Z operator ::\n    | [dm] to=steward\n"
                f"    | [human TEXT {OLD}] first\n")
        lines = [(OLD, "TEXT", "first"), (OLD, "TEXT", "second")]
        self.assertEqual(self.run_full_window(tape, lines), 2)
        tape += ("v1 3 2026-11-28T17:45:01.000000Z operator ::\n    | [dm] to=steward\n"
                 f"    | [human TEXT {OLD}] second\n")
        self.assertEqual(self.run_full_window(tape, lines), 0)

    def test_tape_marker_under_other_dm_header_does_not_count(self):
        tape = (f"v1 1 2026-11-28T17:30:00.000000Z operator ::\n    | [dm] to=operator\n"
                f"    | [human TEXT {OLD}] x\n")
        markers, first = hlrs.tape_reached(tape)
        self.assertFalse(markers)
        self.assertEqual(first, hlrs.parse_at("2026-11-28T17:30:00Z"))

    def test_tape_record_counts_its_first_marker_only(self):
        marker = f"[human TEXT {OLD}] same"
        tape = (f"v1 1 2026-11-28T17:45:00.000000Z operator ::\n"
                f"    | [dm] to=steward\n    | {marker}\n"
                f"    | [dm] to=steward\n    | {marker}\n")
        markers, _ = hlrs.tape_reached(tape)
        self.assertEqual(markers, {marker: 1})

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
                       runner=lambda *a, **k: completed(""), voice_probe=lambda: "active")
        self.assertEqual(rc, 3)

    def test_old_lines_outside_window_are_not_judged(self):
        rc, calls = self.run_check(show_text="", lines=[("2026-11-27T13:51:13Z", "VOICE", "old")])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()

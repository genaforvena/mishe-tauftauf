import calendar
import importlib.util
import json
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("htr", ROOT / "checks" / "human-typed-relayed.py")
htr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(htr)

NOW = "2026-11-19T19:00:00Z"


def entry(text, at=NOW, origin_kind="human", prompt="typed", turn="human", is_meta=False,
          sidechain=False, content=None, typ="user"):
    msg = {"role": "user", "content": content if content is not None else text}
    return json.dumps({
        "type": typ,
        "origin": {"kind": origin_kind},
        "turnOrigin": turn,
        "promptSource": prompt,
        "isMeta": is_meta,
        "isSidechain": sidechain,
        "timestamp": at,
        "uuid": f"uuid-{at}-{text[:6]}",
        "message": msg,
    }) + "\n"


def queued_entry(text, at=NOW, origin_kind="human", human_turn=True, sidechain=False):
    return json.dumps({
        "type": "attachment",
        "attachment": {
            "type": "queued_command",
            "prompt": text,
            "source_uuid": f"source-{at}-{text[:6]}",
            "delivery_id": f"delivery-{at}-{text[:6]}",
            "commandMode": "prompt",
            "origin": {"kind": origin_kind},
            "humanTurn": human_turn,
            "timestamp": at,
        },
        "isSidechain": sidechain,
        "timestamp": at,
    }) + "\n"


def assistant(text):
    return json.dumps({"type": "assistant", "turnOrigin": "assistant", "promptSource": None,
                       "message": {"role": "assistant", "content": text}}) + "\n"


class HumanTypedRelayedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "site"
        self.repo = self.tmp / "repo"
        self.sessions = self.tmp / "projects" / htr.slug_for_repo(self.repo)
        self.sessions.mkdir(parents=True)
        self.now = calendar.timegm(time.strptime(NOW, "%Y-%m-%dT%H:%M:%SZ"))
        self.recorder = self.tmp / "fake-mishe"
        self.recorded = self.tmp / "recorded.jsonl"
        self.recorder.write_text(
            f"#!{os.sys.executable}\n"
            "import json, sys\n"
            f"open({str(self.recorded)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        self.recorder.chmod(0o755)

    def cursor(self):
        p = self.home / "human-typed" / "cursor.json"
        return json.loads(p.read_text()) if p.exists() else None

    def run_main(self, relay=False):
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.sessions)] + (["--relay"] if relay else [])
        return htr.main(argv, now=self.now, mishe_bin=str(self.recorder))

    def recorded_calls(self):
        if not self.recorded.exists():
            return []
        return [json.loads(x) for x in self.recorded.read_text().splitlines()]

    def test_slug_matches_claude_projects_convention(self):
        self.assertEqual(htr.slug_for_repo(Path("/x/y/z")), "-x-y-z")
        self.assertTrue(htr.slug_for_repo(self.repo).startswith("-"))

    def test_first_run_registers_transcripts_at_end_and_replays_nothing(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old decision"))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.cursor(), {"a.jsonl": f.stat().st_size})
        self.assertEqual(self.recorded_calls(), [])

    def test_new_human_line_is_reported_and_red_when_old(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        with f.open("ab") as fh:
            fh.write(entry("new decision", at="2026-11-19T18:40:00Z").encode())
        self.assertEqual(self.run_main(), 2)
        self.assertEqual(self.recorded_calls(), [])

    def test_oversized_dm_is_split_under_argv_limit_without_loss(self):
        text = ("é" * 40000) + " tail"  # 2 bytes per char: about 80 KB, over one argv element's worth
        htr.append_dm(text, str(self.recorder))
        calls = self.recorded_calls()
        self.assertGreater(len(calls), 1)
        for c in calls:
            self.assertLess(len(c[-1].encode("utf-8")), 128 * 1024)
        rejoined = "".join(c[-1].split("] ", 1)[1] if c[-1].startswith("[part ") else c[-1]
                           for c in calls)
        self.assertEqual(rejoined, text)

    def test_short_dm_is_sent_unchanged(self):
        htr.append_dm("short", str(self.recorder))
        self.assertEqual(self.recorded_calls(), [["wall", "dm", "--source", "operator",
                                                  "--to", htr.RELAY_TO, "--text", "short"]])

    def test_relay_appends_once_and_advances_cursor(self):
        f = self.sessions / "a.jsonl"
        base = entry("old").encode()
        f.write_bytes(base)
        self.run_main()
        fresh = entry("one").encode() + entry("two").encode() + assistant("reply").encode()
        with f.open("ab") as fh:
            fh.write(fresh)
        self.assertEqual(self.run_main(relay=True), 0)
        calls = self.recorded_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn("one", calls[0][-1])
        self.assertIn("two", calls[1][-1])
        self.assertLess(self.cursor()["a.jsonl"], f.stat().st_size)  # assistant tail not consumed yet
        self.assertEqual(self.run_main(), 0)  # tail consumed, nothing pending
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size)
        self.assertEqual(len(self.recorded_calls()), 2)

    def test_nonhuman_and_nontyped_lines_are_never_relayed(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        noise = (assistant("work") + entry("pasted", prompt="pasted") +
                 entry("meta", is_meta=True) + entry("sidechain", sidechain=True) +
                 entry("toolresult", origin_kind="tool", turn="tool") + "not json\n")
        with f.open("ab") as fh:
            fh.write(noise.encode())
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.recorded_calls(), [])
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size)

    def test_delivered_human_queued_command_is_relayed_once(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        text = "lets try to offload all haiku's load on these ones?"
        noise = json.dumps({
            "type": "queue-operation", "operation": "enqueue", "timestamp": NOW,
            "content": text,
        }) + "\n"
        with f.open("ab") as fh:
            fh.write((noise + queued_entry(text)).encode())
        self.assertEqual(self.run_main(relay=True), 0)
        calls = self.recorded_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn(text, calls[0][-1])
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertEqual(len(self.recorded_calls()), 1)

    def test_nonhuman_or_sidechain_queued_command_is_ignored(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        with f.open("ab") as fh:
            fh.write((queued_entry("tool command", origin_kind="tool") +
                      queued_entry("sidechain command", sidechain=True) +
                      queued_entry("not human", human_turn=False)).encode())
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertEqual(self.recorded_calls(), [])
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size)

    def test_partial_tail_without_human_line_is_not_consumed(self):
        # Review finding on d167da35: a human line caught mid-write, in a file
        # whose new bytes hold no complete human line, must not be consumed.
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        whole = entry("fresh human words", at=NOW)
        head, tail = whole[:len(whole) // 2], whole[len(whole) // 2:]
        with f.open("ab") as fh:
            fh.write(assistant("work").encode() + head.encode())
        self.run_main()
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size - len(head.encode()))
        with f.open("ab") as fh:
            fh.write(tail.encode())
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertEqual(len(self.recorded_calls()), 1)
        self.assertIn("fresh human words", self.recorded_calls()[0][-1])

    def test_list_content_blocks_are_joined(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        content = [{"type": "text", "text": "first"}, {"type": "image", "source": "x"},
                   {"type": "text", "text": "second"}]
        with f.open("ab") as fh:
            fh.write(entry("", content=content).encode())
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertIn("first\nsecond", self.recorded_calls()[-1][-1])

    def test_truncated_session_resets_cursor_without_unknown(self):
        f = self.sessions / "a.jsonl"
        f.write_text(entry("a long original session decision text"))
        self.run_main()
        f.write_text(entry("x"))  # rewritten smaller than the first-run cursor
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size)

    def test_new_transcript_file_registered_at_end(self):
        (self.sessions / "a.jsonl").write_text(entry("old"))
        self.run_main()
        (self.sessions / "b.jsonl").write_text(entry("from a new session"))
        self.assertEqual(self.run_main(), 0)
        self.assertEqual(self.recorded_calls(), [])
        # then its next typed line is caught
        f = self.sessions / "b.jsonl"
        with f.open("ab") as fh:
            fh.write(entry("caught", at="2026-11-19T18:30:00Z").encode())
        self.assertEqual(self.run_main(), 2)

    def test_missing_sessions_dir_is_unknown(self):
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.tmp / "nowhere")]
        self.assertEqual(htr.main(argv, now=self.now, mishe_bin="x"), 3)

    def test_corrupt_cursor_is_unknown(self):
        (self.sessions / "a.jsonl").write_text(entry("old"))
        self.run_main()
        (self.home / "human-typed" / "cursor.json").write_text("{nope")
        self.assertEqual(self.run_main(), 3)

    def test_publication_refusal_withholds_text_to_evidence_and_advances(self):
        # Gate refuses any DM containing JSON; the line must not block the relay forever.
        gate = self.tmp / "gated-mishe"
        gate.write_text(
            f"#!{os.sys.executable}\n"
            "import json, sys\n"
            "text = sys.argv[-1]\n"
            "if '{' in text:\n"
            "    sys.stderr.write('mishe-tauftauf: publication correction required; private report: x'); sys.exit(1)\n"
            f"open({str(self.recorded)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        )
        gate.chmod(0o755)
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        with f.open("ab") as fh:
            fh.write(entry('paste {"imports": {"react": "x"}}').encode())
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.sessions), "--relay"]
        self.assertEqual(htr.main(argv, now=self.now, mishe_bin=str(gate)), 0)
        self.assertEqual(self.cursor()["a.jsonl"], f.stat().st_size)
        withheld = list((self.home / "human-typed" / "withheld").glob("*.txt"))
        self.assertEqual(len(withheld), 1)
        self.assertIn('"imports"', withheld[0].read_text())
        calls = self.recorded_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("withheld", calls[0][-1])
        self.assertIn("human-typed/withheld/", calls[0][-1])

    def test_relay_failure_keeps_cursor_at_last_relayed_line(self):
        fails = self.tmp / "failing-mishe"
        fails.write_text(f"#!{os.sys.executable}\nimport sys\nsys.exit(1)\n")
        fails.chmod(0o755)
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        with f.open("ab") as fh:
            fh.write((entry("one") + entry("two")).encode())
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.sessions), "--relay"]
        self.assertEqual(htr.main(argv, now=self.now, mishe_bin=str(fails)), 2)
        # no cursor write happened: both lines stay pending
        self.assertLess(self.cursor()["a.jsonl"], f.stat().st_size)

    def test_stale_observer_write_cannot_replay_a_relayed_line(self):
        # The 120 s dry run writes cursors too. If it read cursors before a
        # typed line arrived and its stale map lands after the relay advanced,
        # the line must not be DM'd twice.
        f = self.sessions / "a.jsonl"
        f.write_text(entry("old"))
        self.run_main()
        with f.open("ab") as fh:
            fh.write(assistant("noise").encode())
        real_write = htr.write_cursors
        stale = {}

        def capture(path, cursors, reset=()):
            stale["map"] = json.loads(json.dumps(cursors))

        htr.write_cursors = capture
        try:
            self.assertEqual(self.run_main(), 0)
        finally:
            htr.write_cursors = real_write
        self.assertIn("map", stale)
        with f.open("ab") as fh:
            fh.write(entry("fresh human directive").encode())
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertEqual(len(self.recorded_calls()), 1)
        real_write(self.home / "human-typed" / "cursor.json", stale["map"])
        self.assertEqual(self.run_main(relay=True), 0)
        self.assertEqual(len(self.recorded_calls()), 1)


    def run_main_with_timer(self, state, error=None):
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.sessions),
                "--require-timer", "mishe-human-typed-relay.timer"]
        with mock.patch.object(htr, "relay_timer_state", return_value=(state, error)) as probe:
            rc = htr.main(argv, now=self.now, mishe_bin=str(self.recorder))
        return rc, probe

    def test_active_relay_timer_stays_green(self):
        rc, probe = self.run_main_with_timer("active")
        self.assertEqual(rc, 0)
        probe.assert_called_once_with("mishe-human-typed-relay.timer")

    def test_inactive_relay_timer_is_red_with_no_pending_lines(self):
        # The dark lane: no typed line has gone stale, but the relay is gone.
        self.assertEqual(self.run_main_with_timer("inactive")[0], 2)

    def test_unreadable_timer_state_is_unknown_not_red(self):
        self.assertEqual(self.run_main_with_timer(None, "systemctl missing")[0], 3)

    def run_main_with_service(self, result, error=None):
        argv = ["--home", str(self.home), "--repo", str(self.repo),
                "--sessions", str(self.sessions),
                "--require-service", "mishe-human-typed-relay.service"]
        with mock.patch.object(htr, "relay_service_result", return_value=(result, error)) as probe:
            rc = htr.main(argv, now=self.now, mishe_bin=str(self.recorder))
        return rc, probe

    def test_successful_relay_service_stays_green(self):
        rc, probe = self.run_main_with_service("success")
        self.assertEqual(rc, 0)
        probe.assert_called_once_with("mishe-human-typed-relay.service")

    def test_failed_relay_service_is_red_with_no_pending_lines(self):
        # The dark lane: timer active, no stale line, but the one-shot failed.
        self.assertEqual(self.run_main_with_service("exit-code")[0], 2)

    def test_unreadable_service_result_is_unknown_not_red(self):
        self.assertEqual(self.run_main_with_service(None, "systemctl missing")[0], 3)

if __name__ == "__main__":
    unittest.main()

"""The process-table adapter decodes columns and refuses to guess.

``ps -eo pid=,ppid=`` is external text. The adapter is the only place that reads
it, so the malformed and truncated shapes it can take are pinned here rather
than discovered by a caller that then reaps the wrong process.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from mishe_tauftauf import proc_table


class ProcessTableTests(unittest.TestCase):
    def _decode(self, stdout: str):
        result = subprocess.CompletedProcess([], 0, stdout.encode(), b"")
        with mock.patch.object(proc_table.subprocess, "run", return_value=result):
            return proc_table.children_by_parent()

    def test_columns_decode_to_a_parent_map(self):
        self.assertEqual(
            self._decode("    1       0\n   42       1\n   43       1\n   44      42\n"),
            {0: [1], 1: [42, 43], 42: [44]})

    def test_junk_and_truncated_rows_are_skipped_not_guessed(self):
        self.assertEqual(
            self._decode("  junk line\n  12\n  13      12  extra\n  14      12\n"),
            {12: [14]})

    def test_unreadable_table_is_unknown_not_empty(self):
        # None is UNKNOWN: "no rows" must not be read as "no children" (a wake engine was cut
        # at 600 s of silence on 2026-11-17 while its bash job was still running).
        result = subprocess.CompletedProcess([], 1, b"", b"ps: not found")
        with mock.patch.object(proc_table.subprocess, "run", return_value=result):
            self.assertIsNone(proc_table.children_by_parent())

    def test_missing_ps_binary_is_unknown_not_empty(self):
        with mock.patch.object(proc_table.subprocess, "run", side_effect=FileNotFoundError("ps")):
            self.assertIsNone(proc_table.children_by_parent())

    def test_undecodable_table_is_unknown_not_empty(self):
        failure = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        with mock.patch.object(proc_table.subprocess, "run", side_effect=failure):
            self.assertIsNone(proc_table.children_by_parent())

    def test_a_blocked_read_is_unknown_and_the_timeout_reaches_subprocess(self):
        """The hard-cap kill reads the table before killing; a blocked read must not hold it.

        Measured 2026-11-17: an untimed read let a 2 s hard cap fire at +10.02 s while the
        engine wrote 960 bytes more, and a wake emitted about 2.5 min past its cap the same day.
        """
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        (directory / "ps").write_text("#!/bin/sh\nsleep 5\n")
        (directory / "ps").chmod(0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = str(directory) + os.pathsep + old
        try:
            started = time.monotonic()
            self.assertIsNone(proc_table.children_by_parent(timeout=0.3))
            elapsed = time.monotonic() - started
        finally:
            os.environ["PATH"] = old
        self.assertLess(elapsed, 2.0)

    def test_a_read_timeout_is_unknown_not_empty(self):
        expired = subprocess.TimeoutExpired(["ps"], 0.2)
        with mock.patch.object(proc_table.subprocess, "run", side_effect=expired):
            self.assertIsNone(proc_table.children_by_parent(timeout=0.2))


    def test_pane_pids_accepts_text_output(self):
        self.assertEqual(proc_table.pane_pids("4242\njunk\n4243\n"), [4242, 4243])

    def test_pane_pids_decode_and_skip_junk(self):
        self.assertEqual(proc_table.pane_pids(b"4242\n4243\n"), [4242, 4243])
        self.assertEqual(proc_table.pane_pids(b"4242\n\nnot-a-pid\n"), [4242])
        self.assertEqual(proc_table.pane_pids(b""), [])

    def test_pane_records_decode_session_window_pid(self):
        self.assertEqual(
            proc_table.pane_records("mishe-tauftauf|senses|4242\nandroid-body|senses|4243\n"),
            [("mishe-tauftauf", "senses", 4242), ("android-body", "senses", 4243)])

    def test_pane_records_skip_junk_not_guess_a_session(self):
        self.assertEqual(
            proc_table.pane_records("mishe-tauftauf|senses\nmishe-tauftauf|senses|x\n\n"),
            [])

    def test_mind_pane_records_returns_only_pane_1(self):
        self.assertEqual(
            proc_table.mind_pane_records(
                "mishe-tauftauf|senses|4242|1\n"
                "mishe-tauftauf|senses|4243|2\n"
                "android-body|senses|4244|1\n"),
            [("mishe-tauftauf", "senses", 4242), ("android-body", "senses", 4244)])

    def test_mind_pane_records_skip_junk(self):
        self.assertEqual(
            proc_table.mind_pane_records("mishe-tauftauf|senses|4242\n"
                                         "mishe-tauftauf|senses|x|1\n"
                                         "mishe-tauftauf|senses|4243|2\n\n"),
            [])

    def test_pane_commands_decode_session_pid_command_and_cwd(self):
        self.assertEqual(
            proc_table.pane_commands(
                "mishe-tauftauf|4242|env PYTHONPATH=/srv/pin/src pain watch senses|/srv/site\n"
                "android-body|4243|env PYTHONPATH=/tmp/ci/src pain watch senses|/tmp/ci\n"),
            [("mishe-tauftauf", "4242",
              "env PYTHONPATH=/srv/pin/src pain watch senses", "/srv/site"),
             ("android-body", "4243",
              "env PYTHONPATH=/tmp/ci/src pain watch senses", "/tmp/ci")])

    def test_pane_commands_skip_junk_and_truncated_rows(self):
        # The separator is not quoted, so a command carrying one pushes the
        # cwd into the fourth field: only a truncated row or a pid that is not
        # a number is junk.
        self.assertEqual(
            proc_table.pane_commands(
                "mishe-tauftauf|4242|env A=1|/srv/site|/extra\n"
                "mishe-tauftauf|4243\n"
                "mishe-tauftauf|4244|env A=1|/srv/site\n"
                "mishe-tauftauf|x|env A=1|/srv/site\n\n"),
            [("mishe-tauftauf", "4242", "env A=1", "/srv/site|/extra"),
             ("mishe-tauftauf", "4244", "env A=1", "/srv/site")])

    def test_pane_windows_decode_window_index_dead_pid(self):
        self.assertEqual(
            proc_table.pane_windows("health 0 0 4242\nhealth 1 0 4243\ntail 0 1 4244\n"),
            [("health", "0", "0", "4242"), ("health", "1", "0", "4243"), ("tail", "0", "1", "4244")])

    def test_pane_windows_skip_junk_truncated_and_non_decimal_pid(self):
        self.assertEqual(
            proc_table.pane_windows("health 0 0\nhealth 0 0 x\n\njunk row here now\n"),
            [])

    def test_window_names_decode_one_name_per_line(self):
        self.assertEqual(
            proc_table.window_names(b"genome\nledger\ntail\n"),
            ["genome", "ledger", "tail"])

    def test_window_names_accepts_text_output(self):
        self.assertEqual(proc_table.window_names("genome\nledger\n"), ["genome", "ledger"])

    def test_window_names_skips_blank_lines(self):
        self.assertEqual(proc_table.window_names(b"genome\n\n   \nledger\n"), ["genome", "ledger"])


    def test_pane_field_decodes_one_value_or_empty(self):
        self.assertEqual(proc_table.pane_field(b"4242\n"), "4242")
        self.assertEqual(proc_table.pane_field("  0  "), "0")
        self.assertEqual(proc_table.pane_field(b""), "")

    def test_pane_field_rejects_extra_rows_and_undecodable_values(self):
        for raw in (b"one\ntwo\n", b"\xff"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                proc_table.pane_field(raw)

    def test_launch_argv_preserves_quoted_arguments(self):
        self.assertEqual(proc_table.launch_argv(
            b"env 'PYTHONPATH=/srv/a b/src' /site/minds/genome\n"),
            ["env", "PYTHONPATH=/srv/a b/src", "/site/minds/genome"])

    def test_launch_argv_rejects_empty_malformed_or_undecodable_commands(self):
        for raw in (b"", b"env 'unfinished", b"\xff"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                proc_table.launch_argv(raw)

    def test_pane_environ_pythonpath_splits_nul_fields(self):
        self.assertEqual(
            proc_table.pane_environ_pythonpath(b"HOME=/srv\0PYTHONPATH=/srv/pin/src\0TERM=xterm\0"),
            ["/srv/pin/src"])
        self.assertEqual(
            proc_table.pane_environ_pythonpath(b"PYTHONPATH=/a:/b\0\0"), ["/a", "/b"])
        self.assertEqual(proc_table.pane_environ_pythonpath(b"HOME=/srv\0TERM=xterm\0"), [])

    def test_pane_environ_pythonpath_replaces_undecodable_bytes(self):
        self.assertEqual(
            proc_table.pane_environ_pythonpath(b"PYTHONPATH=/srv/\xff/src\0"), ["/srv/\ufffd/src"])

    def test_read_pane_pythonpath_reads_a_live_process_environment(self):
        # Wait for the child to exec before reading /proc/<pid>/environ: at fork
        # the kernel still reports the parent's environment, so an immediate read
        # is a race, not evidence.
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import sys, time; sys.stdout.write('ready'); sys.stdout.flush(); time.sleep(5)"],
            stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": "/srv/live/src"})
        try:
            self.assertIsNotNone(proc.stdout)
            self.assertEqual(proc.stdout.read(5), b"ready")
            self.assertEqual(proc_table.read_pane_pythonpath(str(proc.pid)), ["/srv/live/src"])
        finally:
            proc.kill()
            proc.wait()

    def test_read_pane_pythonpath_returns_empty_for_an_unreadable_pid(self):
        self.assertEqual(proc_table.read_pane_pythonpath(""), [])
        self.assertEqual(proc_table.read_pane_pythonpath("not-a-pid"), [])

    def test_pane_root_drops_the_src_leaf_only(self):
        self.assertEqual(proc_table.pane_root("/srv/pin/src"), "/srv/pin")
        self.assertEqual(proc_table.pane_root("/srv/pin"), "/srv/pin")
        self.assertEqual(proc_table.pane_root("/srv/srcpad"), "/srv/srcpad")

    def test_read_cgroup_unit_returns_the_owning_systemd_unit(self):
        # Read this very test process: its cgroup is always readable, and the
        # decoder must hand back exactly the last path component the kernel
        # wrote, whatever slice it names.
        unit = proc_table.read_cgroup_unit(str(os.getpid()))
        self.assertTrue(unit)
        self.assertNotIn("/", unit)

    def test_read_cgroup_unit_empty_for_unreadable_pid(self):
        self.assertEqual(proc_table.read_cgroup_unit(""), "")
        self.assertEqual(proc_table.read_cgroup_unit("not-a-pid"), "")
        self.assertEqual(proc_table.read_cgroup_unit("999999999"), "")

    def test_belongs_to_session_accepts_both_plant_keeper_shapes(self):
        self.assertTrue(proc_table.belongs_to_session(
            "mishe-self-development-current-session.scope",
            "mishe-self-development-current"))
        self.assertTrue(proc_table.belongs_to_session(
            "mishe-self-development-current-session-9f3a2b1c4d5e6f708192a3b4c5d6e7f8.service",
            "mishe-self-development-current"))

    def test_belongs_to_session_rejects_a_foreign_test_keeper(self):
        # A finished test's keeper shares the shared socket while nothing
        # restarts it; a same-prefix session must not be mistaken for the
        # plant's own keeper.
        self.assertFalse(proc_table.belongs_to_session(
            "mishe-self-development-current-extra-session-1.service",
            "mishe-self-development-current"))
        self.assertFalse(proc_table.belongs_to_session(
            "mishe-tauftauf-test-2052154-2e8e4ec20b-session-69098cb50e994a759167cd47c622babc.service",
            "mishe-self-development-current"))
        self.assertFalse(proc_table.belongs_to_session(
            "android-body-session.scope", "mishe-self-development-current"))
        self.assertFalse(proc_table.belongs_to_session("", "mishe-self-development-current"))
        self.assertFalse(proc_table.belongs_to_session("x-session.scope", ""))

    def test_belongs_to_session_rejects_malformed_same_prefix_units(self):
        # A same-prefix unit matching neither documented shape must be
        # rejected; the old prefix check accepted these and could hide drift.
        session = "mishe-self-development-current"
        self.assertFalse(proc_table.belongs_to_session(
            session + "-sessionx.scope", session))
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-foreign.scope", session))
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-foreign.service", session))
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-.service", session))

    def test_belongs_to_session_rejects_non_32_hex_service_suffix(self):
        # uuid4().hex is exactly 32 lowercase hex chars; shorter, longer,
        # or non-hex suffixes are not producer-shaped units.
        session = "mishe-self-development-current"
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-9f3a.service", session))          # short hex
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-9f3a2b1c4d5e6f708192a3b4c5d6e7f80aa.service", session))  # long hex
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-9f3a2b1c4d5e6f708192a3b4c5d6e7f8g.service", session))  # non-hex
        self.assertFalse(proc_table.belongs_to_session(
            session + "-session-9F3A2B1C4D5E6F708192A3B4C5D6E7F80.service", session))  # uppercase


    def test_git_reflog_entries_pair_each_sha_with_its_message(self):
        raw = ("a" * 40 + " reset: moving to HEAD~1\n"
               + "b" * 40 + " commit: senses: stop reporting checked drift rows\n")
        self.assertEqual(proc_table.git_reflog_entries(raw),
                         [("a" * 40, "reset: moving to HEAD~1"),
                          ("b" * 40, "commit: senses: stop reporting checked drift rows")])

    def test_git_reflog_entries_skip_junk_and_messageless_lines(self):
        self.assertEqual(proc_table.git_reflog_entries("junk line\n" + "c" * 40 + "   \n"), [])

    def test_git_path_names_keeps_only_nonblank_paths(self):
        self.assertEqual(proc_table.git_path_names("src/a.py\n\ntests/test_a.py\n"),
                         ["src/a.py", "tests/test_a.py"])
        self.assertEqual(proc_table.git_path_names(""), [])


class ServerContainmentTests(unittest.TestCase):
    """Placement of a tmux server from its cgroup path and memory.max reads."""

    PATH = "/user.slice/user-1000.slice/mishe-plants.slice/server.scope"

    def _cgroup(self, root, rel, text):
        node = root.joinpath(*rel.split("/"))
        node.mkdir(parents=True, exist_ok=True)
        (node / "memory.max").write_text(text)

    def _containment(self, root, path=PATH):
        with mock.patch.object(proc_table, "read_cgroup_path", return_value=path):
            return proc_table.server_containment("42", cgroup_root=root)

    def test_no_memory_max_readable_is_unknown_not_unbounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(self._containment(Path(tmp)))

    def test_all_nodes_readable_and_max_is_unbounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice/server.scope", "max\n")
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice", "max\n")
            self.assertEqual(self._containment(root), "unbounded:mishe-plants.slice")

    def test_finite_ancestor_bound_establishes_containment_despite_unreadable_leaf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice", "1073741824\n")
            self.assertEqual(self._containment(root), "contained:mishe-plants.slice")

    def test_unreadable_node_beside_max_nodes_stays_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice", "max\n")
            self.assertIsNone(self._containment(root))

    def test_garbled_memory_max_is_not_a_finite_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice/server.scope", "")
            self._cgroup(root, "user.slice/user-1000.slice/mishe-plants.slice", "max\n")
            self.assertIsNone(self._containment(root))

    def test_path_outside_managed_slices_is_uncontained_without_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self._containment(Path(tmp), "/user.slice/mishe.slice/run.scope"),
                             "uncontained:/user.slice/mishe.slice/run.scope")
class SandboxProcessScanTests(unittest.TestCase):
    """A synthetic /proc tree: the scan reads only what the fixture provides."""

    LIFELINE = "0::/user.slice/user-1000.slice/mishe-lifeline.slice/tmux-spawn-x.scope\n"
    PLANTS = "0::/user.slice/user-1000.slice/mishe-plants.slice/tmux-spawn-y.scope\n"

    def _proc(self, root, pid, cgroup=None, argv=b"", cwd=None):
        entry = root / str(pid)
        entry.mkdir()
        if cgroup is not None:
            (entry / "cgroup").write_text(cgroup)
        if argv is not None:
            (entry / "cmdline").write_bytes(argv)
        if cwd is not None:
            (entry / "cwd").symlink_to(cwd)
        return entry

    def test_argv_marker_inside_lifeline_is_a_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "home"
            cwd.mkdir()
            self._proc(root, 4001, self.LIFELINE,
                       b"tmux\0-S\0/tmp/pytest-of-mesh-home/pytest-205/mishe-test-tmux0/tmux-1000/default\0",
                       cwd=str(cwd))
            matches, unreadable = proc_table.scan_sandbox_processes(proc_root=root)
            self.assertEqual(matches, [{"pid": 4001, "cwd": str(cwd), "marker": "pytest-of-"}])
            self.assertEqual(unreadable, 0)

    def test_cwd_marker_matches_watcher_loops_without_argv_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sandbox = root / "sandbox"
            sandbox.mkdir()
            self._proc(root, 4002, self.LIFELINE, b"python3\0-m\0mishe_tauftauf\0pain\0watch\0genome\0",
                       cwd=str(sandbox))
            matches, _ = proc_table.scan_sandbox_processes(proc_root=root)
            self.assertEqual(matches, [])
            # The sandbox path under a pytest tree is what the watcher's cwd names.
            sandbox2 = root / "pytest-of-mesh-home" / "pytest-205" / "application"
            sandbox2.mkdir(parents=True)
            self._proc(root, 4003, self.LIFELINE, b"python3\0-m\0mishe_tauftauf\0pain\0watch\0health\0",
                       cwd=str(sandbox2))
            matches, _ = proc_table.scan_sandbox_processes(proc_root=root)
            self.assertEqual([m["pid"] for m in matches], [4003])
            self.assertEqual(matches[0]["marker"], "pytest-of-")

    def test_marker_outside_the_slice_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._proc(root, 4004, self.PLANTS, b"tmux\0-S\0/tmp/pytest-of-x/mishe-test-tmux0/default\0")
            self._proc(root, 4005, None, b"tmux\0-S\0/tmp/pytest-of-x/mishe-test-tmux0/default\0")
            matches, unreadable = proc_table.scan_sandbox_processes(proc_root=root)
            self.assertEqual(matches, [])
            self.assertEqual(unreadable, 1)

    def test_unreadable_cwd_is_counted_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._proc(root, 4006, self.LIFELINE, b"python3\0-m\0health\0", cwd=None)
            matches, unreadable = proc_table.scan_sandbox_processes(proc_root=root)
            self.assertEqual(matches, [])
            self.assertEqual(unreadable, 1)

    def test_non_numeric_entries_are_skipped_and_missing_root_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "self").mkdir()
            self.assertEqual(proc_table.scan_sandbox_processes(proc_root=root), ([], 0))
            with self.assertRaises(OSError):
                proc_table.scan_sandbox_processes(proc_root=root / "absent")


if __name__ == "__main__":
    unittest.main()

    def test_read_process_comm_returns_empty_for_unreadable_pid(self):
        self.assertEqual(proc_table.read_process_comm(""), "")
        self.assertEqual(proc_table.read_process_comm("not-a-pid"), "")

    def test_is_tmux_server_rejects_non_tmux_wrappers(self):
        # rnsh wraps `tmux new-session -A` in its arguments: comm is rnsh,
        # not tmux, so it must not read as a server.
        import subprocess
        probe = subprocess.run(["pgrep", "-f", "tmux new-session"],
                               capture_output=True, timeout=2)
        if probe.returncode != 0:
            self.skipTest("no tmux-argument processes live")
        for pid_text in probe.stdout.decode().split():
            if not pid_text.isdigit():
                continue
            comm = proc_table.read_process_comm(pid_text)
            argv = proc_table.read_pane_cmdline(pid_text)
            expected = comm.startswith("tmux") and "new-session" in argv
            self.assertEqual(proc_table.is_tmux_server(pid_text), expected,
                             f"pid={pid_text} comm={comm!r}")


class GitAncestryCountTests(unittest.TestCase):
    def test_counts_distinct_nonblank_commit_lines(self):
        raw = "a" * 40 + "\n" + "b" * 40 + "\n\n" + "a" * 40 + "\n"
        self.assertEqual(proc_table.git_ancestry_count(raw), 2)

    def test_empty_output_counts_zero(self):
        self.assertEqual(proc_table.git_ancestry_count(""), 0)


def test_git_revert_named_shas_reads_only_full_named_commits():
    """Revert messages name the full reverted commit; entries without a name yield nothing."""
    from mishe_tauftauf import proc_table

    twin = "5" * 40
    raw = (f"{'9' * 40}\x00Revert \"x\"\n\nThis reverts commit {twin}.\n\x01"
           f"{'8' * 40}\x00Undo the test change\n\x01"
           f"{'7' * 40}\x00This reverts commit abc123.\n\x01")
    assert proc_table.git_revert_named_shas(raw) == [twin]
    assert proc_table.git_revert_named_shas("") == []


def test_placement_unshielded_names_only_drift_placements():
    """Containment placements are classified by the adapter, not by callers.

    ``contained:`` and an unreadable (None-mapped) reading are not drift; the two
    drift prefixes are. Callers classify through this predicate so the parsing
    boundary stays with this adapter.
    """
    assert proc_table.placement_unshielded("uncontained:/user.slice/x.service")
    assert proc_table.placement_unshielded("unbounded:mishe-plants.slice")
    assert not proc_table.placement_unshielded("contained:mishe-plants.slice")
    assert not proc_table.placement_unshielded("unreadable")


def test_cwd_script_refs_joins_a_shell_loop_script_to_its_release_cwd():
    """A shell wrapper's ``python3 tools/x.py;`` token names a release only via cwd."""
    sha = "3" * 40
    refs = proc_table.cwd_script_refs(
        "sh -c while :; do clear; python3 tools/house_view.py; sleep 60; done",
        f"/site/releases/{sha}")
    assert refs == [(sha, "tools/house_view.py")]


def test_cwd_script_refs_distinguishes_no_release_from_unreadable_cwd():
    """A cwd outside a release names nothing; a script with an unreadable cwd is unknown."""
    assert proc_table.cwd_script_refs("python tools/x.py", "/home/user") == []
    assert proc_table.cwd_script_refs("python tools/x.py", None) is None
    assert proc_table.cwd_script_refs("sleep 60", None) == []

def test_release_refs_scoped_to_a_releases_root():
    """With a root, only refs under it count; without one, any site's refs count."""
    sha = "4" * 40
    own = f"python /site/releases/{sha}/tools/worker.py"
    foreign = f"python /other/releases/{sha}/tools/worker.py"
    assert proc_table.release_script_refs(own, "/site/releases") == [(sha, "tools/worker.py")]
    assert proc_table.release_script_refs(foreign, "/site/releases") == []
    assert proc_table.release_script_refs(foreign) == [(sha, "tools/worker.py")]
    assert proc_table.cwd_script_refs(
        "python tools/worker.py", f"/other/releases/{sha}/tools", "/site/releases") == []
    assert proc_table.cwd_script_refs(
        "python tools/worker.py", f"/site/releases/{sha}/tools", "/site/releases") == [
            (sha, "tools/worker.py")]
    assert proc_table.cwd_script_refs(
        "python tools/worker.py", f"/other/releases/{sha}/tools") == [
            (sha, "tools/worker.py")]


def test_process_start_seconds_is_epoch_time_from_starttime_and_btime():
    stat = "7 (tmux: server) S 1 7 7 0 -1 0 0 0 0 0 10 10 0 0 20 0 1 0 250 0 0\n"
    assert proc_table.process_start_seconds(stat, "cpu 1 2 3\nbtime 1000\n", 100) == 1002.5


def test_process_start_seconds_is_unknown_for_malformed_input():
    # UNKNOWN, not 0 and not btime alone: a partial table must not read as "started at boot".
    assert proc_table.process_start_seconds("7 (short) S 1", "btime 1000\n", 100) is None
    assert proc_table.process_start_seconds("7 (x) S " + "0 " * 25, "cpu 1 2 3\n", 100) is None
    assert proc_table.process_start_seconds("7 (x) S " + "0 " * 25, "btime notanumber\n", 100) is None


def test_open_file_pids_finds_holders_by_fd_target_and_skips_unreadable(tmp_path):
    proc = tmp_path / "proc"; lock = tmp_path / "lock"; lock.write_text("")
    for pid, fds in (("111", {3: str(lock), 4: "/dev/null"}), ("222", {5: "/dev/null"}),
                    ("333", {6: str(lock) + " (deleted)"}), ("self", {})):
        (proc / pid / "fd").mkdir(parents=True)
        for fd, target in fds.items():
            (proc / pid / "fd" / str(fd)).symlink_to(target)
    # A process that exited mid-scan: its fd table is unreadable, not empty evidence.
    (proc / "444").mkdir()
    assert proc_table.open_file_pids(lock, proc_root=proc) == ["111"]


def test_open_file_pids_is_unknown_when_proc_is_unreadable(tmp_path):
    assert proc_table.open_file_pids(tmp_path / "lock", proc_root=tmp_path / "absent") is None

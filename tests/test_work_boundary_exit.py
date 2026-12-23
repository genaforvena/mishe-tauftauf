"""unit_last_exit falls back to the unit's journal when systemd has forgotten its exit timestamps."""
import subprocess

from mishe_tauftauf import work_boundary

UNIT = "mishe-wake@field-review.service"
# A garbage-collected inactive unit has no manager exit timestamp.
BLANK_EXIT = {"Result": "success", "ExecMainStatus": "0",
              "ExecMainExitTimestamp": "", "InactiveEnterTimestamp": ""}


def _patch(monkeypatch, journal_stdout):
    def fake_run(argv, **kwargs):
        assert argv[0] == "journalctl"
        return subprocess.CompletedProcess(argv, 0, stdout=journal_stdout)
    monkeypatch.setattr(subprocess, "run", fake_run)


def test_blank_systemd_timestamps_read_clean_finish_from_journal(monkeypatch):
    _patch(monkeypatch,
           "1794497544.575783 mesh-home systemd[1154]: mishe-wake@field-review.service: Failed with result 'exit-code'.\n"
           "1794501864.174608 mesh-home systemd[1154]: Finished mishe-wake@field-review.service - Mishe wake field-review.\n")
    assert work_boundary.unit_last_exit(UNIT, BLANK_EXIT) == (1794501864.174608, True)


def test_latest_journal_exit_being_a_failure_stays_unclean(monkeypatch):
    _patch(monkeypatch,
           "1794501864.174608 mesh-home systemd[1154]: Finished mishe-wake@field-review.service - Mishe wake field-review.\n"
           "1794505000.000000 mesh-home systemd[1154]: mishe-wake@field-review.service: Failed with result 'exit-code'.\n")
    assert work_boundary.unit_last_exit(UNIT, BLANK_EXIT) == (1794505000.0, False)


def test_no_exit_event_in_journal_stays_unknown(monkeypatch):
    _patch(monkeypatch, "")
    assert work_boundary.unit_last_exit(UNIT, BLANK_EXIT) is None


def test_a_busy_refusal_is_not_recovery(monkeypatch):
    # 2026-12-19 03:34:01Z steward: the restart waited on its own open dispatch and printed "busy"; exit 0,
    # nothing ran, and the RED cleared to failure-recovered. The finish belongs to a run that did no work, so
    # the latest work exit is still the preceding failure. journalctl prints newest first, as here.
    _patch(monkeypatch,
           "1797651241.930000 mesh-home systemd[1145]: Finished mishe-wake@steward.service - Mishe wake steward.\n"
           "1797651241.922000 mesh-home python[2584320]: wake steward: busy (another wake is running)\n"
           "1797651241.100240 mesh-home systemd[1145]: Failed to start mishe-wake@steward.service - Mishe wake steward.\n"
           "1797651241.100240 mesh-home systemd[1145]: mishe-wake@steward.service: Failed with result 'exit-code'.\n")
    assert work_boundary.unit_last_exit("mishe-wake@steward.service", BLANK_EXIT) == (1797651241.10024, False)


def test_a_held_start_is_not_recovery(monkeypatch):
    # 2026-12-19 04:13:05Z discover: a hold was written while the start waited; exit 0, no engine, RED cleared.
    # The held finish is skipped and the preceding failed exit decides.
    _patch(monkeypatch,
           "1797651185.600000 mesh-home systemd[1145]: Finished mishe-wake@discover.service - Mishe wake discover.\n"
           "1797651185.500000 mesh-home python[3053925]: wake discover: held (hold or delivery admission arrived while waiting)\n"
           "1797649519.000000 mesh-home systemd[1145]: Failed to start mishe-wake@discover.service - Mishe wake discover.\n")
    assert work_boundary.unit_last_exit("mishe-wake@discover.service", BLANK_EXIT) == (1797649519.0, False)


def test_a_previous_busy_does_not_taint_a_later_real_run(monkeypatch):
    # The outcome line belongs to the invocation before the last start: a run cut without printing an outcome
    # is judged by its own "Finished", as before.
    _patch(monkeypatch,
           "1797657601.000000 mesh-home systemd[1145]: Finished mishe-wake@steward.service - Mishe wake steward.\n"
           "1797657600.000000 mesh-home python[3022341]: wake steward: reconciled (reconciled by wake-steward-1)\n"
           "1797651241.930000 mesh-home systemd[1145]: Finished mishe-wake@steward.service - Mishe wake steward.\n"
           "1797651241.922000 mesh-home python[2584320]: wake steward: busy (another wake is running)\n")
    assert work_boundary.unit_last_exit("mishe-wake@steward.service", BLANK_EXIT) == (1797657601.0, True)


def test_a_later_skip_does_not_hide_the_real_recovery(monkeypatch):
    # 2026-12-20 witness: the 21:47Z failure was followed by a real reconciled run at 22:33Z, then a separate
    # "skipped (nothing owed)" start 10 seconds later. The latest exit alone read unclean and kept
    # failed-mishe-wake-witness-service RED for over an hour after the unit had actually recovered.
    _patch(monkeypatch,
           "1797806002.708822 mesh-home systemd[1145]: Finished mishe-wake@witness.service - Mishe wake witness.\n"
           "1797806001.263127 mesh-home python[1610444]: wake witness: skipped (nothing owed)\n"
           "1797805985.170141 mesh-home systemd[1145]: Finished mishe-wake@witness.service - Mishe wake witness.\n"
           "1797805984.929359 mesh-home python[1286204]: wake witness: reconciled (reconciled by wake-witness-1)\n"
           "1797803271.681875 mesh-home systemd[1145]: Failed to start mishe-wake@witness.service - Mishe wake witness.\n"
           "1797803271.681498 mesh-home systemd[1145]: mishe-wake@witness.service: Failed with result 'exit-code'.\n"
           "1797803269.878917 mesh-home python[991514]: wake witness: unknown (engine exit -9 without a yield)\n")
    assert work_boundary.unit_last_exit("mishe-wake@witness.service", BLANK_EXIT) == (1797805985.170141, True)


def test_only_no_work_exits_stay_unclean_at_the_newest(monkeypatch):
    _patch(monkeypatch,
           "1797806002.708822 mesh-home systemd[1145]: Finished mishe-wake@witness.service - Mishe wake witness.\n"
           "1797806001.263127 mesh-home python[1610444]: wake witness: skipped (nothing owed)\n"
           "1797803271.681875 mesh-home systemd[1145]: Failed to start mishe-wake@witness.service - Mishe wake witness.\n"
           "1797803271.681498 mesh-home systemd[1145]: mishe-wake@witness.service: Failed with result 'exit-code'.\n")
    assert work_boundary.unit_last_exit("mishe-wake@witness.service", BLANK_EXIT) == (1797803271.681875, False)


def test_a_failure_before_a_skip_still_reads_unclean(monkeypatch):
    _patch(monkeypatch,
           "1797806002.708822 mesh-home systemd[1145]: Finished mishe-wake@witness.service - Mishe wake witness.\n"
           "1797806001.263127 mesh-home python[1610444]: wake witness: skipped (nothing owed)\n"
           "1797803271.681875 mesh-home systemd[1145]: Failed to start mishe-wake@witness.service - Mishe wake witness.\n")
    assert work_boundary.unit_last_exit("mishe-wake@witness.service", BLANK_EXIT) == (1797803271.681875, False)


def test_a_failure_after_a_no_work_line_still_reads_unclean(monkeypatch):
    # A no-work line before a failed exit must not let the walk-back skip the failure and report the
    # earlier clean finish as recovery (review 2026-12-23).
    _patch(monkeypatch,
           "1797803271.681875 mesh-home systemd[1145]: mishe-wake@witness.service: Failed with result 'exit-code'.\n"
           "1797803271.000000 mesh-home python[991514]: wake witness: busy (another wake is running)\n"
           "1797803260.000000 mesh-home systemd[1145]: Finished mishe-wake@witness.service - Mishe wake witness.\n")
    assert work_boundary.unit_last_exit("mishe-wake@witness.service", BLANK_EXIT) == (1797803271.681875, False)


def _git_shallow_boundary(tmp_path):
    # A shallow clone whose boundary is newer than the pin: `pin..HEAD` cannot be walked
    # even though the pin is an ancestor, and git says "Invalid revision range".
    upstream = tmp_path / "upstream"; upstream.mkdir()
    def run(*args):
        return subprocess.check_output(["git", "-C", str(upstream), *args], text=True).strip()
    run("init", "-q"); run("config", "user.name", "t"); run("config", "user.email", "t@e.org")
    (upstream / "a").write_text("a"); run("add", "."); run("commit", "-qm", "one"); pin = run("rev-parse", "HEAD")
    (upstream / "a").write_text("b"); run("add", "."); run("commit", "-qm", "two")
    (upstream / "a").write_text("c"); run("add", "."); run("commit", "-qm", "three")
    clone = tmp_path / "clone"
    subprocess.check_output(["git", "clone", "-q", "--depth", "1", f"file://{upstream}", str(clone)], text=True,
                            stderr=subprocess.STDOUT)
    return clone, pin


def test_commits_after_names_a_shallow_boundary_instead_of_a_bare_git_error(tmp_path):
    clone, pin = _git_shallow_boundary(tmp_path)
    with __import__("pytest").raises(ValueError) as exc:
        work_boundary.commits_after(clone, pin)
    assert "shallow" in str(exc.value) and pin[:7] in str(exc.value) and "--deepen" in str(exc.value)

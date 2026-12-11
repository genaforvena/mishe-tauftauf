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

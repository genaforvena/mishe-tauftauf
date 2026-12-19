"""run_check('health') must serialise on the same lock as the health producer (Witness 58cee7a3 objection)."""
import fcntl

import pytest

from mishe_tauftauf import checks
from mishe_tauftauf.checks import HealthPublishBusy, run_check





def test_check_uses_the_program_after_the_separator(tmp_path):
    """`mishe check SLUG -- PROGRAM` (docs/getting-started.md) must run PROGRAM.

    main() splits argv at ``--`` into args.cmd before argparse, so cmd_check saw an
    empty program list and refused with "check requires a program after --".
    """
    from mishe_tauftauf.cli import cmd_check

    args = type("Args", (), {"home": tmp_path, "slug": "probe", "program": [], "cmd": ["sh", "-c", "exit 3"]})
    assert cmd_check(args) == 0
    report = (tmp_path / "observations" / "probe").read_text(encoding="utf-8")
    assert "check: sh -c 'exit 3'" in report
    assert "exit: 3" in report


def test_health_check_publishes_when_lock_free(tmp_path):
    path = run_check(tmp_path, "health", ["true"])
    assert path == tmp_path / "observations" / "health"
    assert "exit: 0" in path.read_text(encoding="utf-8")


def test_health_check_refused_while_lock_held(tmp_path):
    lock_path = tmp_path / "observations" / checks.HEALTH_REFRESH_LOCK
    lock_path.parent.mkdir(parents=True)
    with lock_path.open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(HealthPublishBusy):
            run_check(tmp_path, "health", ["true"])
    assert not (tmp_path / "observations" / "health").exists()


def test_other_slugs_do_not_take_health_lock(tmp_path):
    lock_path = tmp_path / "observations" / checks.HEALTH_REFRESH_LOCK
    lock_path.parent.mkdir(parents=True)
    with lock_path.open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = run_check(tmp_path, "witness", ["true"])
    assert path.name == "witness"


def test_check_report_stamps_the_loaded_commit(tmp_path):
    sha = "e" * 40
    release = tmp_path / "releases" / sha
    release.mkdir(parents=True)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "current").symlink_to(release)
    path = run_check(tmp_path, "probe", ["true"])
    assert f"commit: {sha}\n" in path.read_text(encoding="utf-8")


def test_check_report_commit_is_unknown_without_a_pin(tmp_path):
    path = run_check(tmp_path, "probe", ["true"])
    assert "commit: unknown\n" in path.read_text(encoding="utf-8")

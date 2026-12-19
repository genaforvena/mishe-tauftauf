"""``mishe check`` finds a script in the caller's directory (novice round 6, 2026-12-19).

A newcomer followed the book with ``weeds-check.sh`` in the current directory and got a report
reading ``launch: failed``, ``exit: 127``, ``No such file or directory``: the child was looked up
in PATH only. ``signal run`` already resolved a relative program; ``check`` now does too, and a
bare name that exists in the cwd is made absolute.
"""
import os
from pathlib import Path

from mishe_tauftauf.checks import resolve_program, run_check


def test_a_bare_script_in_the_cwd_is_found_by_name(tmp_path, monkeypatch):
    script = tmp_path / "weeds-check.sh"
    script.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    assert resolve_program(["weeds-check.sh"]) == [str(script), ]
    assert resolve_program(["weeds-check.sh", "arg"]) == [str(script), "arg"]


def test_an_absolute_program_and_a_bare_name_elsewhere_are_left_alone(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_program(["/bin/true"]) == ["/bin/true"]
    assert resolve_program(["true"]) == ["true"]          # PATH lookup, nothing in the cwd
    assert resolve_program(["missing.sh"]) == ["missing.sh"]


def test_a_relative_path_program_is_made_absolute(tmp_path, monkeypatch):
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "c.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert resolve_program(["sub/c.sh"]) == [str(sub / "c.sh")]


def test_run_check_records_the_childs_real_exit(tmp_path, monkeypatch):
    script = tmp_path / "weeds-check.sh"
    script.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    report = run_check(tmp_path / "site", "weeds", ["weeds-check.sh"]).read_text(encoding="utf-8")
    assert "launch: ok" in report and "exit: 2" in report

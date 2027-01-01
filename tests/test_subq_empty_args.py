"""checks/subq-empty-args.py: hourly count of subq-proxy empty-argument lines, per tool."""
import os
import stat
import subprocess
import sys
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "subq-empty-args.py"


def run_with_journal(tmp_path: Path, journal: str, exit_code: int = 0) -> subprocess.CompletedProcess:
    fake = tmp_path / "journalctl"
    fake.write_text(f"#!/bin/sh\ncat <<'EOF'\n{journal}EOF\nexit {exit_code}\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    return subprocess.run([sys.executable, str(CHECK)], capture_output=True, text=True, env=env)


def test_green_below_limit_names_tools(tmp_path):
    journal = "subq-proxy empty-arguments tool=bash raw=str\n" * 3 + "subq-proxy 200 OK\n"
    done = run_with_journal(tmp_path, journal)
    assert done.returncode == 0
    assert done.stdout.startswith("GREEN subq-empty-args: 3 empty-argument calls")
    assert "bash 3" in done.stdout


def test_red_at_limit(tmp_path):
    journal = "subq-proxy empty-arguments tool=read raw=none\n" * 20
    done = run_with_journal(tmp_path, journal)
    assert done.returncode == 1
    assert done.stdout.startswith("RED subq-empty-args: 20 empty-argument calls")


def test_zero_is_green(tmp_path):
    done = run_with_journal(tmp_path, "subq-proxy 200 OK\n")
    assert done.returncode == 0
    assert "0 empty-argument calls" in done.stdout


def test_unknown_when_journal_unreadable(tmp_path):
    done = run_with_journal(tmp_path, "", exit_code=1)
    assert done.returncode == 2
    assert done.stdout.startswith("UNKNOWN subq-empty-args")

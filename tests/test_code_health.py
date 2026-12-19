import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("code_health", REPO / "checks" / "code-health.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)


def test_counts_above_baseline_are_red_per_rule():
    level, text = check.judge_counts("lint", {"F401": 3, "F841": 1}, {"F401": 2, "F841": 5})
    assert level == "RED" and "F401 2->3" in text and "F841" not in text


def test_a_new_rule_class_is_red_even_if_the_total_fell():
    level, _ = check.judge_counts("lint", {"F821": 1}, {"F401": 10})
    assert level == "RED"


def test_counts_below_baseline_are_amber_and_equal_is_green():
    assert check.judge_counts("types", {"errors": 3}, {"errors": 5})[0] == "AMBER"
    assert check.judge_counts("types", {"errors": 5}, {"errors": 5})[0] == "GREEN"


def test_coverage_tolerance_and_unknown_baseline():
    assert check.judge_coverage({"percent": 70.0}, {"percent": 70.4})[0] == "GREEN"
    assert check.judge_coverage({"percent": 69.0}, {"percent": 70.4})[0] == "RED"
    assert check.judge_coverage({"percent": 75.0}, {"percent": 70.4})[0] == "AMBER"
    assert check.judge_coverage({"percent": 70.0}, {})[0] == "UNKNOWN"


def test_write_baseline_only_lowers(tmp_path):
    (tmp_path / check.BASELINE).write_text(json.dumps({"lint": {"F401": 5}, "coverage": {"percent": 60.0}}))
    check.write_baseline(tmp_path, {"lint": {"F401": 4}, "coverage": {"percent": 61.0}})
    with pytest.raises(ValueError):
        check.write_baseline(tmp_path, {"lint": {"F401": 4, "F841": 1}})
    with pytest.raises(ValueError):
        check.write_baseline(tmp_path, {"coverage": {"percent": 50.0}})
    assert json.loads((tmp_path / check.BASELINE).read_text())["lint"] == {"F401": 4}


def test_coverage_report_missing_stale_or_malformed_is_unknown(tmp_path):
    now = time.time()
    with pytest.raises(check.Unknown):
        check.read_coverage(tmp_path / "none.json", now, 9)
    report = tmp_path / "c.json"
    report.write_text("{}")
    with pytest.raises(check.Unknown):
        check.read_coverage(report, now, 9)
    report.write_text(json.dumps({"totals": {"percent_covered": 71.234}}))
    assert check.read_coverage(report, now, 9) == {"percent": 71.23}
    os.utime(report, (now - 20 * 86400,) * 2)
    with pytest.raises(check.Unknown):
        check.read_coverage(report, now, 9)


@pytest.mark.parametrize("total", ['"NaN"', "1e999", "null", "true", "-0.001", "100.001"])
def test_invalid_coverage_total_returns_unknown(tmp_path, capsys, total):
    (tmp_path / check.BASELINE).write_text('{"coverage": {"percent": 81.87}}')
    report = tmp_path / "coverage.json"
    report.write_text('{"totals": {"percent_covered": ' + total + '}}')
    code = check.main(["--home", str(tmp_path), "--repo", str(tmp_path), "--only", "coverage",
                       "--coverage-json", str(report)])
    assert code == 3
    assert "UNKNOWN" in capsys.readouterr().err


def test_coverage_measures_the_requested_checkout_under_a_pinned_pythonpath(tmp_path, monkeypatch):
    pytest.importorskip("coverage")
    repo = tmp_path / "checkout"
    release = tmp_path / "release"
    for tree in (repo, release):
        package = tree / "src" / "mishe_tauftauf"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("origin = " + repr(tree.name) + "\n")
    (repo / "conftest.py").write_bytes((REPO / "conftest.py").read_bytes())
    (repo / "test_origin.py").write_text(
        "import mishe_tauftauf\n"
        "def test_origin():\n"
        "    assert mishe_tauftauf.origin == 'checkout'\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(release / "src"))
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.chdir(tmp_path)
    report = tmp_path / "coverage.json"

    check.measure_coverage(sys.executable, Path("checkout"), report)

    assert check.read_coverage(report, time.time(), 9) == {"percent": 100.0}

FAILING_SUITE = "def test_fails():\n    assert 1 == 2, 'the real failure'\n"


def test_a_failing_suite_keeps_the_failure_tail_in_its_unknown(tmp_path):
    # A coverage run cut by the unit timeout left only "the suite failed under coverage
    # (exit N)" with no cause. The tail is where pytest puts the failure.
    pytest.importorskip("coverage")
    package = tmp_path / "src" / "mishe_tauftauf"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (tmp_path / "conftest.py").write_bytes((REPO / "conftest.py").read_bytes())
    (tmp_path / "test_fails.py").write_text(FAILING_SUITE)
    with pytest.raises(check.Unknown) as caught:
        check.measure_coverage(sys.executable, tmp_path, tmp_path / "coverage.json")
    assert "the real failure" in str(caught.value)
    assert not (tmp_path / "coverage.json").exists()

def test_a_timed_out_run_keeps_the_tail_it_had_printed():
    # The cut is a subprocess.TimeoutExpired, not an exit code: it carries the output so far
    # as bytes. Dropping it left "timed out after Ns" with no cause for each unit-timeout cut.
    with pytest.raises(check.Unknown) as caught:
        check._run([sys.executable, "-c",
                    "print('setup done', flush=True); print('MARKER still running', flush=True); "
                    "import time; time.sleep(30)"], Path("."), timeout=1)
    assert "timed out after 1s" in str(caught.value)
    assert "MARKER still running" in str(caught.value)



def test_missing_tool_is_unknown_not_green(tmp_path, capsys):
    (tmp_path / check.BASELINE).write_text(json.dumps({"lint": {}}))
    code = check.main(["--home", str(tmp_path), "--repo", str(tmp_path), "--only", "lint",
                       "--tools-python", str(tmp_path / "no-such-python")])
    assert code == 3 and "UNKNOWN" in capsys.readouterr().err


def test_missing_baseline_is_unknown(tmp_path, capsys):
    assert check.main(["--home", str(tmp_path), "--repo", str(tmp_path), "--only", "lint"]) == 3
    assert "baseline" in capsys.readouterr().err


def _committed_repo(tmp_path, *, committed_code, dirty_code=None):
    import subprocess
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / check.BASELINE).write_text(json.dumps({"lint": {}}))
    (repo / "pyproject.toml").write_text("[tool.ruff.lint]\nselect=[\"F\"]\n")
    (repo / "src" / "mod.py").write_text(committed_code)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c"], cwd=repo, check=True)
    if dirty_code is not None:
        (repo / "src" / "mod.py").write_text(dirty_code)
    return repo


def test_committed_lint_ignores_uncommitted_f821(tmp_path, capsys):
    pytest.importorskip("ruff")
    repo = _committed_repo(tmp_path, committed_code="x = 1\n", dirty_code="y = undefined_name\n")
    code = check.main(["--home", str(tmp_path), "--repo", str(repo), "--only", "lint",
                       "--committed", "--tools-python", sys.executable])
    assert code == 0 and "GREEN" in capsys.readouterr().out


def test_committed_lint_is_red_when_head_has_f821(tmp_path, capsys):
    pytest.importorskip("ruff")
    repo = _committed_repo(tmp_path, committed_code="y = undefined_name\n")
    code = check.main(["--home", str(tmp_path), "--repo", str(repo), "--only", "lint",
                       "--committed", "--tools-python", sys.executable])
    assert code == 2 and "F821 0->1" in capsys.readouterr().err


def test_committed_unknown_for_coverage_and_write_baseline_and_non_repo(tmp_path, capsys):
    repo = _committed_repo(tmp_path, committed_code="x = 1\n")
    assert check.main(["--home", str(tmp_path), "--repo", str(repo), "--only", "coverage", "--committed"]) == 3
    assert check.main(["--home", str(tmp_path), "--repo", str(repo), "--only", "lint",
                       "--committed", "--write-baseline"]) == 3
    plain = tmp_path / "plain"; plain.mkdir()
    (plain / check.BASELINE).write_text(json.dumps({"lint": {}}))
    (plain / "src").mkdir()
    assert check.main(["--home", str(tmp_path), "--repo", str(plain), "--only", "lint", "--committed"]) == 3

"""Controlled-failure tests for checks/decision-path-single.py (stdlib only)."""
import importlib.util
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "decision-path-single.py"
spec = importlib.util.spec_from_file_location("decision_path_single", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

TRANSPORT_TEXT = 'PROTOCOLS = frozenset({"systemone", "systemone-v1"})\n'


def _repo(tmp_path):
    package = tmp_path / "src" / "mishe_tauftauf"
    package.mkdir(parents=True)
    (package / "decision_provider.py").write_text(TRANSPORT_TEXT, encoding="utf-8")
    return tmp_path


def test_clean_state_is_done(tmp_path):
    assert check.evaluate(_repo(tmp_path)) == (0, "retired paths absent; one systemone transport")


@pytest.mark.parametrize("name", check.RETIRED)
def test_each_retired_path_reopens_the_goal(tmp_path, name):
    repo = _repo(tmp_path)
    target = repo / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    status, reason = check.evaluate(repo)
    assert status == 1 and name in reason


def test_missing_transport_reopens_the_goal(tmp_path):
    repo = _repo(tmp_path)
    (repo / check.TRANSPORT).unlink()
    assert check.evaluate(repo)[0] == 1


def test_second_endpoint_module_reopens_the_goal(tmp_path):
    repo = _repo(tmp_path)
    (repo / "src" / "mishe_tauftauf" / "other.py").write_text(
        'URL = "https://routerai.ru' + check.ENDPOINT + '"\n', encoding="utf-8")
    status, reason = check.evaluate(repo)
    assert status == 1 and "other.py" in reason


def test_second_module_with_the_unprefixed_endpoint_reopens_the_goal(tmp_path):
    repo = _repo(tmp_path)
    (repo / "src" / "mishe_tauftauf" / "other.py").write_text(
        'URL = "https://example.invalid/v1/systemone"\n', encoding="utf-8")
    assert check.evaluate(repo)[0] == 1


def test_changed_protocol_set_reopens_the_goal(tmp_path):
    repo = _repo(tmp_path)
    (repo / check.TRANSPORT).write_text('PROTOCOLS = frozenset({"systemone", "other"})\n', encoding="utf-8")
    assert check.evaluate(repo)[0] == 1


def test_missing_protocol_set_is_unknown(tmp_path):
    repo = _repo(tmp_path)
    (repo / check.TRANSPORT).write_text("VALUE = 1\n", encoding="utf-8")
    assert check.evaluate(repo)[0] == 2


def test_unparseable_source_is_unknown_not_done(tmp_path):
    repo = _repo(tmp_path)
    (repo / "src" / "mishe_tauftauf" / "broken.py").write_text("def (\n", encoding="utf-8")
    assert check.evaluate(repo)[0] == 2


def test_missing_package_is_unknown(tmp_path):
    assert check.evaluate(tmp_path)[0] == 2


def test_main_exit_codes_and_reasons(tmp_path, capsys):
    repo = _repo(tmp_path)
    assert check.main(["--repo", str(repo)]) == 0
    assert "DONE" in capsys.readouterr().out
    (repo / check.RETIRED[0]).write_text("", encoding="utf-8")
    assert check.main(["--repo", str(repo)]) == 1
    assert "OPEN" in capsys.readouterr().out
    assert check.main(["--repo", str(tmp_path / "missing")]) == 2
    assert "UNKNOWN" in capsys.readouterr().out

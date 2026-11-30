"""routes-atomic-edit: torn route table past the retry bound and abandoned temp siblings are RED."""
from __future__ import annotations

import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("routes_atomic_edit", Path(__file__).parent.parent / "checks" / "routes-atomic-edit.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def site(tmp_path, routes_text='{"roles": {}}'):
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "routes.json").write_text(routes_text, encoding="utf-8")
    return tmp_path


def run(home, capsys):
    code = mod.main(["--home", str(home)])
    return code, capsys.readouterr().out


def test_decodable_table_and_no_temp_is_ok(tmp_path, capsys):
    code, out = run(site(tmp_path), capsys)
    assert code == 0 and out.startswith("OK:")


def test_torn_table_past_the_retry_bound_is_red(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(mod, "ROUTE_TORN_READ_RETRY_S", 0.2)
    code, out = run(site(tmp_path, '{"roles": {,}}'), capsys)
    assert code == 2 and "still undecodable" in out


def test_abandoned_temp_sibling_is_red(tmp_path, capsys):
    home = site(tmp_path)
    (home / "engine" / ".routes.json.edit1.tmp").write_text("{}", encoding="utf-8")
    code, out = run(home, capsys)
    assert code == 2 and ".routes.json.edit1.tmp" in out


def test_backup_files_are_not_temp_siblings(tmp_path, capsys):
    home = site(tmp_path)
    (home / "engine" / "routes.json.bak-20261111-steward").write_text("{}", encoding="utf-8")
    code, out = run(home, capsys)
    assert code == 0 and out.startswith("OK:")


def test_missing_engine_dir_is_unknown(tmp_path, capsys):
    code, out = run(tmp_path, capsys)
    assert code == 3 and out.startswith("UNKNOWN:")

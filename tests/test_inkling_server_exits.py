"""Drill for checks/inkling-server-exits.py: an unexpected inkling-server exit goes RED, a clean journal stays GREEN.

Pure: the journal text and log tail are fixtures, so no unit is touched.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "checks" / "inkling-server-exits.py"

EXIT_LINE = (
    "Nov 29 02:21:07 mesh-home systemd[1116]: inkling-server.service: "
    "Main process exited, code=exited, status=1/FAILURE"
)
STARTED = "Nov 29 02:23:53 mesh-home systemd[1116]: Started inkling-server.service - Inkling 2 Mini local server"
CLEAN_EXIT = (
    "Nov 29 04:00:00 mesh-home systemd[1116]: inkling-server.service: "
    "Main process exited, code=exited, status=0/SUCCESS"
)


def _load():
    spec = importlib.util.spec_from_file_location("inkling_server_exits", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_exit_is_green():
    mod = _load()
    code, lines = mod.evaluate(STARTED + "\n", None, 60)
    assert code == 0
    assert "0 unexpected exit(s)" in lines[0]


def test_clean_status_zero_exit_is_not_counted():
    mod = _load()
    code, _ = mod.evaluate(CLEAN_EXIT + "\n", None, 60)
    assert code == 0


def test_status_one_exit_is_red_and_names_oom_from_log_tail():
    mod = _load()
    log_tail = "x\nCUDA out of memory at ink2_engine.cu:5420\nCUDA out of memory at ink2_engine.cu:5420\n"
    code, lines = mod.evaluate(STARTED + "\n" + EXIT_LINE + "\n", log_tail, 60)
    assert code == 2
    assert "1 unexpected exit(s) in 60 min" in lines[0]
    assert "2 'CUDA out of memory' line(s)" in lines[1]


def test_red_without_log_still_reports_exit():
    mod = _load()
    code, lines = mod.evaluate(EXIT_LINE + "\n", None, 60)
    assert code == 2
    assert len(lines) == 1

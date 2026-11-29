"""Drill for checks/inkling-server-exits.py: an unexpected inkling-server exit goes RED, a clean journal stays GREEN.

Pure: the journal text and log tail are fixtures, so no unit is touched.
"""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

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

def test_oom_reason_reports_measured_headroom():
    """The RED reason names the free VRAM and prefill peak measured just before the OOM."""
    mod = _load()
    tail = "\n".join([
        "prefill workspace: chunk 925, mapped 612 MiB, peak 1932 MiB",
        "sliding K/V: reserve 74 MiB, 404 MiB CUDA free",
        "CUDA out of memory at ink2_engine.cu:5420",
    ]) + "\n"
    code, lines = mod.evaluate(STARTED + "\n" + EXIT_LINE + "\n", tail, 60)
    assert code == 2
    assert "lowest CUDA free before an OOM 404 MiB" in lines[1]
    assert "largest prefill peak before an OOM 1932 MiB" in lines[1]


def test_oom_without_headroom_measurement_stays_unknown():
    """An OOM with no measured free VRAM does not get an invented headroom number."""
    mod = _load()
    tail = "CUDA out of memory at ink2_engine.cu:5420\n"
    _, lines = mod.evaluate(EXIT_LINE + "\n", tail, 60)
    assert "CUDA out of memory" in lines[1]
    assert "CUDA free before an OOM" not in lines[1]


def test_headroom_outside_oom_lookback_is_not_attributed():
    """A free-VRAM reading far from the OOM is not reported as the OOM's headroom."""
    mod = _load()
    tail = "sliding K/V: reserve 74 MiB, 9000 MiB CUDA free\n" + "noise\n" * 20
    tail += "CUDA out of memory at ink2_engine.cu:5420\n"
    _, lines = mod.evaluate(EXIT_LINE + "\n", tail, 60)
    assert "CUDA free before an OOM" not in lines[1]


def test_red_without_log_still_reports_exit():
    mod = _load()
    code, lines = mod.evaluate(EXIT_LINE + "\n", None, 60)
    assert code == 2
    assert len(lines) == 1


@pytest.mark.parametrize(
    ("journal_output", "diagnostic", "expected_code", "expected_detail"),
    [
        ("-- No entries --\n", "", 0, "0 unexpected exit(s)"),
        ("-- No entries --\n", "No journal files were found.\n", 3, "No journal files were found."),
        (EXIT_LINE + "\n", "Some journal files were not opened.\n", 2, "Some journal files were not opened."),
    ],
)
def test_journal_diagnostics_cannot_establish_a_clean_window(
    monkeypatch, capsys, journal_output, diagnostic, expected_code, expected_detail
):
    mod = _load()

    def fake_run(args):
        if args[0] == "journalctl":
            return subprocess.CompletedProcess(args, 0, journal_output, diagnostic)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(mod, "run", fake_run)
    assert mod.main([]) == expected_code
    assert expected_detail in capsys.readouterr().out


def test_unreadable_log_is_not_reported_as_zero_oom(monkeypatch, capsys):
    """A failing `tail` leaves stdout empty; the report must omit the OOM count, not claim 0."""
    mod = _load()

    def fake_run(args, **_kw):
        if args[0] == "journalctl":
            return subprocess.CompletedProcess(args, 0, EXIT_LINE + "\n", "")
        return subprocess.CompletedProcess(args, 1, "", "tail: cannot open log")

    monkeypatch.setattr(mod, "run", fake_run)
    code = mod.main(["--log", "/nonexistent/server.log"])
    out = capsys.readouterr().out
    assert code == 2
    assert "1 unexpected exit(s)" in out
    assert "'CUDA out of memory'" not in out

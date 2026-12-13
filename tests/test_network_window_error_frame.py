"""A pane that draws the view's WINDOW ERROR frame must not leave network-window GREEN.

The view keeps the window alive on a draw failure and says nothing in it is a reading; the
five-minute duty previously judged only the pane's process and code copy, so that loud UNKNOWN
was invisible to the signal meant to wake the resolver.
"""
import importlib.util
import subprocess
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


care = load(REPO / "checks" / "network-care.py", "network_care_error_frame_under_test")
view = load(REPO / "tools" / "network_view.py", "network_view_error_frame_under_test")

HEALTHY = "MISHE NETWORK  03:00:00Z\n  HOME INTERNET: OK\n"
ERROR_FRAME = ("MISHE NETWORK  03:00:00Z   the window cannot draw\n\n"
               "  WINDOW ERROR  ValueError: boom at line 42\n\n"
               "  Nothing in this pane is a network reading until this clears.\n")


def pane_runner(frame, capture_failure=None, capture_code=0):
    """tmux answers list-panes with a live view, and capture-pane with the supplied visible frame."""
    def run(argv, **kwargs):
        if argv[1] == "list-panes":
            return types.SimpleNamespace(returncode=0, stdout="0 1234 python3 tools/network_view.py",
                                         stderr="")
        if argv[1] == "capture-pane":
            if capture_failure is not None:
                raise capture_failure
            return types.SimpleNamespace(returncode=capture_code, stdout=frame, stderr="")
        raise AssertionError(f"unexpected command: {argv}")
    return run


def duty_verdict(monkeypatch, frame, **kwargs):
    monkeypatch.setattr(care.subprocess, "run", pane_runner(frame, **kwargs))
    monkeypatch.setattr(care, "window_process", lambda home, pid, cmd: 0)
    monkeypatch.setattr(care, "window_copy_stale", lambda home, repo: 0)
    return care.window("plants", Path("/tmp"), REPO)


def test_error_frame_is_red(monkeypatch, capsys):
    assert duty_verdict(monkeypatch, ERROR_FRAME) == 2
    assert "pane shows WINDOW ERROR" in capsys.readouterr().err


def test_healthy_frame_is_green(monkeypatch, capsys):
    assert duty_verdict(monkeypatch, HEALTHY) == 0
    assert capsys.readouterr().err == ""


def test_unreadable_pane_text_is_unknown_not_green(monkeypatch):
    assert duty_verdict(monkeypatch, ERROR_FRAME, capture_failure=OSError("tmux gone")) == 3
    assert duty_verdict(monkeypatch, ERROR_FRAME, capture_code=1) == 3


def test_empty_pane_is_unknown_not_green(monkeypatch):
    assert duty_verdict(monkeypatch, "") == 3


def test_view_error_frame_carries_the_duty_marker(monkeypatch):
    def broken_draw():
        raise ValueError("boom")
    monkeypatch.setattr(view, "draw", broken_draw)
    assert care.WINDOW_ERROR_MARKER in view.render_frame()


class _FakeProc:
    """A launched copy whose stdout is a pipe pre-filled with one frame, still running."""

    def __init__(self, frame: str, exited: bool = False):
        self.stdout_r, self.stdout_w = __import__("os").pipe()
        __import__("os").write(self.stdout_w, frame.encode())
        self.stdout = __import__("os").fdopen(self.stdout_r, "rb", buffering=0)
        self.exited = exited

    def poll(self):
        return 0 if self.exited else None


def test_first_frame_status_distinguishes_error_from_healthy():
    # The healthy header carries "derived numbers only"; the error frame also starts
    # "MISHE NETWORK" but carries WINDOW ERROR. The reload gate must tell them apart:
    # approving the error frame is how a mid-edit copy replaced the pane on 2026-12-13.
    healthy = ("MISHE NETWORK  03:00:00Z   derived numbers only; UNKNOWN when not measured\n"
               "  HOME INTERNET: OK\n")
    assert view.first_frame_status(_FakeProc(healthy)) == ("ok", "")
    status, detail = view.first_frame_status(_FakeProc(ERROR_FRAME))
    assert status == "error"
    assert "WINDOW ERROR" in detail
    assert view.first_frame_seen(_FakeProc(ERROR_FRAME)) is False
    assert view.first_frame_seen(_FakeProc(healthy)) is True


def test_a_frame_already_written_by_an_exited_copy_is_still_read():
    # 2026-12-13: a copy that writes its frame and exits at once can be reaped before the
    # parent reads the pipe. A poll-first check called that frame "none" and the copy was
    # refused as exits-at-once (CI runs 49049833672..49050224203). The bytes in the pipe
    # are what was drawn, so an exit only ends the wait once the pipe is empty.
    healthy = "MISHE NETWORK  03:00:00Z   derived numbers only\n"
    assert view.first_frame_status(_FakeProc(healthy, exited=True)) == ("ok", "")
    assert view.first_frame_status(_FakeProc(ERROR_FRAME, exited=True))[0] == "error"
    assert view.first_frame_status(_FakeProc("", exited=True)) == ("none", "")

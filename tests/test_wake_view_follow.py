"""A wake-view pane running an old release must re-exec onto the pin, never die trying.

The pane keeps the code it started with; promoting the pin does not restart it
(`checks/outer-pane-code.py` only detects the stale pane, and it found this one
RED at 04:06Z on 2026-12-14). `tools/wake_view.py` therefore follows the pin
itself, by the same rule as `tools/map_view.py`: a pin move re-execs the pane
from the pinned release root after the new copy proves it runs, a checkout run
follows its own file, and a non-interactive or `--once` run prints one report.
"""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


view = load(REPO / "tools" / "wake_view.py", "wake_view_under_test")

GOOD_REPORT = ("import argparse\n\n\ndef main():\n"
               "    argparse.ArgumentParser().parse_args()\n"
               "    print('WAKE VIEW')\n\n\n"
               "if __name__ == '__main__':\n    main()\n")


def fake_release(tmp_path, text=GOOD_REPORT):
    tools = tmp_path / "tools"
    tools.mkdir(parents=True)
    (tools / "wake_view.py").write_text(text)
    return tools / "wake_view.py"


def test_unchanged_files_do_not_reexec(monkeypatch):
    calls = []
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    stamp = view.own_stamp()
    assert view.maybe_reexec(stamp) == stamp
    assert calls == []


def test_a_pin_move_reexecs_from_the_release_root(tmp_path, monkeypatch):
    calls, cwd_seen = [], []
    fake = fake_release(tmp_path)
    monkeypatch.setattr(view, "reload_files", lambda: (fake,))
    monkeypatch.setattr(view.os, "execv",
                        lambda *a: (calls.append(a), cwd_seen.append(Path.cwd())))
    view.maybe_reexec((("old",), (0,)))
    assert len(calls) == 1
    assert calls[0][1][1] == str(fake)
    assert cwd_seen == [tmp_path]


def test_a_copy_that_does_not_run_is_not_exec_d(tmp_path, monkeypatch):
    calls = []
    fake = fake_release(tmp_path, text="import argparse\nargparse\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake,))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    old = (("old",), (0,))
    assert view.maybe_reexec(old) == old  # kept, retried on the next redraw
    assert calls == []


def test_a_copy_that_does_not_compile_is_not_exec_d(tmp_path, monkeypatch):
    calls = []
    fake = fake_release(tmp_path, text="def broken(:\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake,))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    old = (("old",), (0,))
    assert view.maybe_reexec(old) == old
    assert calls == []


def test_checkout_run_watches_its_own_file(tmp_path, monkeypatch):
    site = tmp_path / "site"
    (site / "releases" / "abc123").mkdir(parents=True)
    (site / "runtime").mkdir(parents=True)
    (site / "runtime" / "current").symlink_to(site / "releases" / "abc123")
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: None)
    (tmp_path / "wake_view.py").write_text("")
    monkeypatch.setattr(view, "__file__", str(tmp_path / "wake_view.py"))
    assert view.reload_files() == (tmp_path / "wake_view.py",)


def test_release_run_watches_the_pinned_file(tmp_path, monkeypatch):
    site = tmp_path / "site"
    pin = site / "releases" / "abc123"
    (pin / "tools").mkdir(parents=True)
    (site / "runtime").mkdir(parents=True)
    (site / "runtime" / "current").symlink_to(pin)
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: site / "releases" / "old999")
    assert view.reload_files() == (pin / "tools" / "wake_view.py",)


def test_a_pin_move_to_identical_bytes_still_reads_as_stale(tmp_path, monkeypatch):
    site = tmp_path / "site"
    (site / "runtime").mkdir(parents=True)
    for name in ("A", "B"):
        tools = site / "releases" / name / "tools"
        tools.mkdir(parents=True)
        (tools / "wake_view.py").write_text("x = 1\n")
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: site / "releases" / "A")
    (site / "runtime" / "current").symlink_to(site / "releases" / "A")
    stamp_a = view.own_stamp()
    (site / "runtime" / "current").unlink()
    (site / "runtime" / "current").symlink_to(site / "releases" / "B")
    assert view.own_stamp() != stamp_a


def test_once_prints_one_report_and_exits(capsys):
    assert view.main(["--once", "--home", "/nonexistent"]) == 3
    assert "UNKNOWN" in capsys.readouterr().err

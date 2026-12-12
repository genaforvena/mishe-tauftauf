"""A map pane running an old release must re-exec onto the pin, never die trying.

The pane keeps the code it started with; promoting the pin does not restart it
(`checks/outer-pane-code.py` only detects the stale pane). `tools/map_view.py`
therefore follows the pin itself: a new copy that compiles, imports, draws a
frame and stays up replaces the pane (chdir + exec from the pinned release
root, so the pane cwd keeps naming the code it runs); a copy that fails any
probe is refused and the old pane keeps drawing. A copy loaded from a checkout
follows its own files instead of jumping to the pin, so a manual run is never
silently moved. Patterns mirror tests/test_network_window_staleness.py.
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


view = load(REPO / "tools" / "map_view.py", "map_view_under_test")

GOOD_LOOP = ("import sys\nimport time\n\n\n"
             "if __name__ == '__main__':\n"
             "    while True:\n"
             "        sys.stdout.write('SENSES MAP\\n')\n"
             "        sys.stdout.flush()\n"
             "        time.sleep(0.05)\n")


def fake_release(tmp_path, view_text=GOOD_LOOP, tiles_text=""):
    """A site release dir whose tools/ holds a fake view and model."""
    tools = tmp_path / "tools"
    tools.mkdir(parents=True)
    (tools / "map_view.py").write_text(view_text)
    (tools / "map_tiles.py").write_text(tiles_text)
    return tools / "map_view.py", tools / "map_tiles.py"


def test_unchanged_files_do_not_reexec(monkeypatch):
    calls = []
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    stamp = view.own_stamp()
    assert view.maybe_reexec(stamp) == stamp
    assert calls == []
    assert view.REFUSED is None


def test_release_pane_follows_the_pin(tmp_path, monkeypatch):
    calls = []
    cwd_seen = []
    fake_view, fake_tiles = fake_release(tmp_path)
    monkeypatch.setattr(view, "reload_files", lambda: (fake_view, fake_tiles))
    monkeypatch.setattr(view.os, "execv",
                        lambda *a: (calls.append(a), cwd_seen.append(Path.cwd())))
    view.maybe_reexec((0, 0))  # a copy that starts is exec'd, so this does not return here
    assert len(calls) == 1
    assert calls[0][1][1] == str(fake_view)
    assert cwd_seen == [tmp_path]  # chdir to the release root before exec
    assert view.REFUSED is None


def test_changed_file_that_does_not_compile_is_not_run(tmp_path, monkeypatch):
    calls = []
    fake_view, fake_tiles = fake_release(tmp_path, view_text="def broken(:\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake_view, fake_tiles))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    monkeypatch.setattr(view, "REFUSED", None)
    old = (0, 0)
    assert view.maybe_reexec(old) == old  # keeps the old stamp, retried next redraw
    assert calls == []
    assert "SyntaxError" in view.REFUSED[0]


def test_copy_that_compiles_but_fails_at_import_is_not_run(tmp_path, monkeypatch):
    calls = []
    fake_view, fake_tiles = fake_release(tmp_path, view_text="VALUE = missing_name + 1\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake_view, fake_tiles))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    monkeypatch.setattr(view, "REFUSED", None)
    old = (0, 0)
    assert view.maybe_reexec(old) == old
    assert calls == []
    assert "NameError" in view.REFUSED[0]


def test_a_copy_that_draws_one_frame_then_exits_is_not_run(tmp_path, monkeypatch):
    # A save cut inside the guard after a complete statement: imports, has the
    # guard, prints one frame and exits. The pane would vanish on re-exec.
    calls = []
    fake_view, fake_tiles = fake_release(
        tmp_path,
        view_text="import sys\n\n\nif __name__ == '__main__':\n"
                  "    sys.stdout.write('SENSES MAP\\n')\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake_view, fake_tiles))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    monkeypatch.setattr(view, "REFUSED", None)
    old = (0, 0)
    assert view.maybe_reexec(old) == old
    assert calls == []
    assert "draws one frame and exits" in view.REFUSED[0]


def test_a_copy_truncated_before_its_main_block_is_not_run(tmp_path, monkeypatch):
    calls = []
    fake_view, fake_tiles = fake_release(tmp_path, view_text="VALUE = 1\n")
    monkeypatch.setattr(view, "reload_files", lambda: (fake_view, fake_tiles))
    monkeypatch.setattr(view.os, "execv", lambda *a: calls.append(a))
    monkeypatch.setattr(view, "REFUSED", None)
    old = (0, 0)
    assert view.maybe_reexec(old) == old
    assert calls == []
    assert "main block" in view.REFUSED[0]


def test_an_edit_back_to_the_running_stamp_clears_the_refusal(monkeypatch):
    monkeypatch.setattr(view, "REFUSED", ("stale reason", 0.0))
    stamp = view.own_stamp()
    assert view.maybe_reexec(stamp) == stamp
    assert view.REFUSED is None


def test_refused_line_says_the_copy_still_runs(monkeypatch):
    monkeypatch.setattr(view, "REFUSED", ("NameError: brew", 0.0))
    line = view.refused_line()
    assert "EDIT REFUSED" in line
    assert "NameError: brew" in line
    assert "still running the copy" in line


def test_checkout_run_does_not_follow_the_pin(tmp_path, monkeypatch):
    # Only a pane loaded from a site release follows runtime/current; a run from
    # the checkout watches its own files, so a manual loop is never moved.
    site = tmp_path / "site"
    (site / "releases" / "abc123").mkdir(parents=True)
    (site / "runtime").mkdir(parents=True)
    (site / "runtime" / "current").symlink_to(site / "releases" / "abc123")
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: None)
    monkeypatch.setattr(view, "OWN_FILES", (tmp_path / "v.py", tmp_path / "t.py"))
    (tmp_path / "v.py").write_text("")
    (tmp_path / "t.py").write_text("")
    files = view.reload_files()
    assert files == (tmp_path / "v.py", tmp_path / "t.py")


def test_release_run_watches_the_pinned_files(tmp_path, monkeypatch):
    site = tmp_path / "site"
    pin = site / "releases" / "abc123"
    (pin / "tools").mkdir(parents=True)
    (site / "runtime").mkdir(parents=True)
    (site / "runtime" / "current").symlink_to(pin)
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: site / "releases" / "old999")
    files = view.reload_files()
    assert files == (pin / "tools" / "map_view.py", pin / "tools" / "map_tiles.py")


def test_a_pin_move_to_identical_bytes_still_reads_as_stale(tmp_path, monkeypatch):
    # Two releases holding byte-identical copies share mtimes; the stamp must
    # still differ across the pin move or the pane never follows the pin.
    site = tmp_path / "site"
    (site / "runtime").mkdir(parents=True)
    for name in ("A", "B"):
        tools = site / "releases" / name / "tools"
        tools.mkdir(parents=True)
        (tools / "map_view.py").write_text("x = 1\n")
        (tools / "map_tiles.py").write_text("y = 2\n")
    (site / "runtime" / "current").symlink_to(site / "releases" / "A")
    monkeypatch.setattr(view, "SITE_PATH", site)
    monkeypatch.setattr(view, "loaded_release_root", lambda: site / "releases" / "A")
    stamp_a = view.own_stamp()
    (site / "runtime" / "current").unlink()
    (site / "runtime" / "current").symlink_to(site / "releases" / "B")
    assert view.own_stamp() != stamp_a


def test_the_survival_probe_never_reads_the_live_site(tmp_path, monkeypatch):
    # 2026-12-12: the probe kept MISHE_SEED_HOME from the pane's environment, and that
    # name wins over MISHE_TAUFTAUF_HOME in the resolver, so the throwaway home was inert
    # and the probe drew from the live site.
    seen = {}

    class FakeProc:
        returncode = 0
        stdout = None
        stderr = None

        def poll(self):
            return 0

        def wait(self, timeout=None):
            raise view.subprocess.TimeoutExpired("probe", timeout or 0)  # still running: survives

        def kill(self):
            pass

        def communicate(self):
            return b"", b""

    def fake_popen(argv, **kwargs):
        seen.update(kwargs.get("env") or {})
        return FakeProc()

    monkeypatch.setenv("MISHE_SEED_HOME", "/live/site")
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", "/live/site")
    monkeypatch.setattr(view.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(view, "first_frame_seen", lambda proc: True)
    ok, why = view.copy_survives(tmp_path / "map_view.py")
    assert ok, why
    assert seen["MISHE_SEED_HOME"] == seen["MISHE_TAUFTAUF_HOME"]
    assert seen["MISHE_SEED_HOME"] != "/live/site"

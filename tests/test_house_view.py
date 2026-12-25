"""house_view: plain words first, UNKNOWN when unmeasured, fits the 41 x 170 pane."""
import importlib.util
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


house_predict, house_view = load("house_predict"), load("house_view")

D0 = 498_648 * 3600

def test_value_treats_pre_fix_all_dim_motion_as_unknown():
    dim = {"camera": {"living room": {"n": 5, "luma_max": 16.0, "motion": 0.001}}}
    assert house_view.value(dim, "lr_motion") is None
    fixed = {"camera": {"living room": {"n": 5, "luma_max": 16.0, "dim_pairs": 4, "motion": 0.001}}}
    assert house_view.value(fixed, "lr_motion") == 0.001
    lit = {"camera": {"living room": {"n": 5, "luma_max": 80.0, "motion": 0.02}}}
    assert house_view.value(lit, "lr_motion") == 0.02


def build(tmp_path, hours=96):
    (tmp_path / "features").mkdir()
    with open(tmp_path / "features" / "house-hourly.jsonl", "w") as fh:
        for i in range(hours):
            t = D0 + i * 3600
            row = {"v": 1, "t": t, "camera": {"living room": {"n": 4, "luma_mean": 50 + (i % 24) * 3, "motion": 0.02}}}
            if i % 5 == 0:
                row["camera"] = {"living room": {"n": 4, "unavailable": 4}}       # an unmeasured hour
            fh.write(json.dumps(row) + "\n")
    return D0 + hours * 3600 + 120


def test_render_fits_the_pane_names_unknown_and_never_invents_numbers(tmp_path):
    now = build(tmp_path)
    house_predict.run(tmp_path, now)
    score = json.loads((tmp_path / "features" / "predictions-score.json").read_text())
    text = house_view.render(tmp_path, now, score, house_view.store_tail(tmp_path / "features" / "house-hourly.jsonl"))
    lines = text.splitlines()
    assert len(lines) <= house_view.MAX_ROWS and max(len(l) for l in lines) <= house_view.MAX_COLS
    assert "hash chain OK" in text and "no live forecast has been scored yet" in text and "retrospective" in text
    bedroom = next(l for l in lines if l.startswith("  bedroom light") and "·" in l)
    assert "UNKNOWN" in bedroom                                            # no bedroom data at all: UNKNOWN, not 0
    assert "·" in next(l for l in lines if l.startswith("  living-room light") and "▁" in l)   # an unmeasured hour is a dot


def test_the_pane_cuts_only_the_replay_tail_and_says_so(tmp_path):
    now = build(tmp_path)
    house_predict.run(tmp_path, now)
    score = json.loads((tmp_path / "features" / "predictions-score.json").read_text())
    text = house_view.render(tmp_path, now, score, house_view.store_tail(tmp_path / "features" / "house-hourly.jsonl"))
    # LIVE, LAST 24 HOURS and SURPRISES are never the part the pane drops; REPLAY is
    assert "LAST 24 HOURS" in text and "SURPRISES" in text and "LIVE (made before the hour" in text
    lines = text.splitlines()
    if any("more lines cut" in l for l in lines):
        assert lines[-1].lstrip().startswith("... ") and "REPLAY tail" in lines[-1]


def test_a_cut_that_reaches_above_replay_never_claims_those_sections_are_visible(tmp_path):
    now = build(tmp_path)
    house_predict.run(tmp_path, now)
    score = json.loads((tmp_path / "features" / "predictions-score.json").read_text())
    tail = house_view.store_tail(tmp_path / "features" / "house-hourly.jsonl")
    lines = house_view.render(tmp_path, now, score, tail, max_rows=20).splitlines()
    assert len(lines) == 20
    assert "reaches above REPLAY" in lines[-1] and "are above it" not in lines[-1]


def test_cli_leaves_room_for_the_newline_in_the_output_terminal(tmp_path, monkeypatch, capsys):
    now = build(tmp_path)
    house_predict.run(tmp_path, now)
    monkeypatch.setattr(house_view.os, "get_terminal_size", lambda fd=1: os.terminal_size((174, 38)))

    assert house_view.main(["--home", str(tmp_path), "--now", str(now)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 37
    assert lines[0].startswith("HOUSE")
    assert "hash chain OK" in "\n".join(lines)
    assert "more lines cut" in lines[-1]


def test_no_score_is_unknown_and_exit_3(tmp_path, capsys):
    assert house_view.main(["--home", str(tmp_path)]) == 3
    assert "UNKNOWN" in capsys.readouterr().err


def test_a_stale_scoreboard_is_flagged_and_a_broken_chain_is_loud(tmp_path):
    now = build(tmp_path)
    house_predict.run(tmp_path, now)
    score = json.loads((tmp_path / "features" / "predictions-score.json").read_text())
    score["chain"] = {"state": "broken", "bad_line": 7, "lines": 9}
    text = house_view.render(tmp_path, now + 7200, score, {})
    assert "STALE: the scoreboard is old" in text and "hash chain BROKEN at line 7" in text


def test_numbers_are_formatted_without_inventing_precision():
    f = house_view.fmt
    assert f(None) == "UNKNOWN" and f(float("nan")) == "UNKNOWN" and f(1757.77) == "1758" and f(0.015432) == "0.0154" and f(35.5) == "35.5"


def test_a_damped_verdict_never_pushes_the_tomorrow_cell_out_of_the_pane():
    # regression: the damped suffix used to sit inline in the h=1 cell and pushed h=24 past column 170
    long_verdict = "damped net loses to the better baseline on this target"
    row = lambda h: {"n": 40, "mae": {"persist": 10.0, "how": 12.0, "damp": 9.0}, "verdict": "last-value beats same-hour",
                     "damp": {"n": 40, "verdict": long_verdict, "mae": {"damp": 9.0}}}
    lines = house_view.table("LIVE", {"lr_light|1": row(1), "lr_light|24": row(24)}, {"lr_light": "lr_light"})
    assert all(len(l) <= house_view.MAX_COLS for l in lines)
    tomorrow = lines[2]
    assert "last-value wins" in tomorrow[96:] and "same " in tomorrow[96:]
    assert long_verdict in lines[3]


def _site_with_release(tmp_path, release_tools):
    releases = tmp_path / "releases" / ("a" * 40)
    (releases / "tools").mkdir(parents=True)
    for name, text in release_tools.items():
        (releases / "tools" / name).write_text(text)
    (tmp_path / "runtime").mkdir(parents=True)
    (tmp_path / "runtime" / "current").symlink_to(releases)
    return tmp_path


def test_reload_target_follows_pin_only_for_release_loaded_copy(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"house_view.py": "# pin copy\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "house_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(house_view, "__file__", str(loaded))
    assert house_view._reload_target(home) == tmp_path / "releases" / ("a" * 40) / "tools" / "house_view.py"
    monkeypatch.setattr(house_view, "__file__", str(ROOT / "tools" / "house_view.py"))
    assert house_view._reload_target(home) == ROOT / "tools" / "house_view.py"


def test_maybe_reexec_keeps_drawing_when_pin_copy_does_not_compile(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"house_view.py": "def broken(:\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "house_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(house_view, "__file__", str(loaded))
    stamp = ("placeholder", 0)
    assert house_view.maybe_reexec(home, stamp) == stamp


def test_maybe_reexec_accepts_no_score_exit_3_from_a_working_copy(tmp_path, monkeypatch):
    # Exit 3 (no score yet) is a valid frame: a pin copy that starts and says
    # UNKNOWN must be followed, not refused forever.
    home = _site_with_release(tmp_path, {"house_view.py": "import sys; print('house: UNKNOWN', file=sys.stderr); raise SystemExit(3)\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "house_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(house_view, "__file__", str(loaded))
    calls = []
    monkeypatch.setattr(house_view.os, "execv", lambda exe, argv: calls.append(argv))
    monkeypatch.setattr(house_view.os, "chdir", lambda p: None)
    house_view.maybe_reexec(home, ("placeholder", 0))
    assert calls and "house_view.py" in calls[0][1]


def test_the_pane_prints_the_edge_and_day_clustered_ci_next_to_the_verdict():
    row = lambda h: {"n": 60, "mae": {"persist": 10.0, "how": 12.0}, "edge": 0.134, "ci": [-0.055, 0.294],
                     "verdict": "not robust",
                     "damp": {"n": 50, "edge": 0.11, "ci": [0.053, 0.151], "verdict": "damped beats the better baseline",
                              "mae": {"damp": 8.9}}}
    lines = house_view.table("LIVE", {"lr_light|1": row(1), "lr_light|24": row(24)}, {"lr_light": "lr_light"})
    assert all(len(l) <= house_view.MAX_COLS for l in lines)
    assert "e +0.134 CI[-0.06,+0.29] not robust" in lines[2]
    assert "damped beats the better baseline" in lines[3] and "CI[+0.05,+0.15]" in lines[3]
    assert "not robust" not in lines[2].split("not robust")[0]   # the word is the verdict, not a lucky substring

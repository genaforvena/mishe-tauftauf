"""The health window's reading of the tending pass: UNKNOWN and RED must never look calm."""
import importlib.util
from pathlib import Path
import os

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("health_view_under_test", REPO / "tools" / "health_view.py")
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)

PASS = """# Mishe tending pass 2026-11-11 10:00:00Z  (host up 1h)

## signals
RED (2): budget (5min), budget-claude (5min)
UNKNOWN (8): a, b
GREEN: 74 of 85

## verdict
NEEDS ATTENTION:
- 1 start-limit refusals in the last hour
"""

CALM = """# Mishe tending pass x

## signals
GREEN: 85 of 85

## verdict
OK
"""


def test_red_signal_is_red_even_when_pass_says_attention():
    head, secs = view.sections(PASS)
    v, why = view.verdict_of(secs)
    assert v == "RED"
    assert "UNKNOWN" in why and "not GREEN" in why


def test_unknown_signals_never_make_an_ok_verdict_silent():
    text = CALM.replace("GREEN: 85 of 85", "UNKNOWN (3): a, b, c\nGREEN: 82 of 85")
    _, secs = view.sections(text)
    v, why = view.verdict_of(secs)
    assert v == "OK" and "3 signal(s) UNKNOWN" in why


def test_missing_pass_renders_unknown(monkeypatch, tmp_path):
    monkeypatch.setattr(view, "TEND", tmp_path / "absent.py")
    monkeypatch.setitem(view._cache, "text", None)
    monkeypatch.setitem(view._cache, "at", 0.0)
    lines = view.render()
    assert lines[2] == "VERDICT: UNKNOWN"
    assert all(len(l) <= view.WIDTH for l in lines)


def test_pass_exit_one_with_report_is_a_result(monkeypatch, tmp_path):
    script = tmp_path / "tend.py"
    script.write_text("import sys\nprint(%r)\nsys.exit(1)\n" % PASS)
    monkeypatch.setattr(view, "TEND", script)
    monkeypatch.setitem(view._cache, "text", None)
    monkeypatch.setitem(view._cache, "at", 0.0)
    text, error = view.run_tend()
    assert error is None and text.startswith("# Mishe tending pass")


# --- WAKES: one line per declared mind, never cut by the window fit -------------------------
import json
import sys
import time

sys.path.insert(0, str(REPO / "tools"))
import tend_wakes  # noqa: E402

HEAD = "# Mishe tending pass 2026-11-11 10:00:00Z  (host up 1h)\n\n"


def _site(tmp_path, names, dispatched=()):
    (tmp_path / "charters").mkdir()
    for name in names:
        (tmp_path / "charters" / f"{name}.md").write_text("charter\n")
    (tmp_path / "dispatch").mkdir()
    (tmp_path / "wakes").mkdir()
    for name in dispatched:
        (tmp_path / "dispatch" / f"{name}.json").write_text(json.dumps({"state": "idle"}))
    return tmp_path


def _rendered(monkeypatch, home, now):
    text = HEAD + "## wakes\n" + "\n".join(line for _, line, _ in tend_wakes.wakes(home, now)) + "\n\n## verdict\nOK\n"
    monkeypatch.setattr(view, "run_tend", lambda: (text, None))
    return view.render(now)


def _wakes_block(lines):
    start = lines.index("WAKES") + 1
    end = next((i for i in range(start, len(lines)) if lines[i] == ""), len(lines))
    return lines[start:end]


def test_every_declared_role_is_in_rendered_wakes(monkeypatch, tmp_path):
    names = ["docs", "genome", "health", "network", "operator", "pub", "rust-plan", "senses", "steward", "field-review"]
    home = _site(tmp_path, names, dispatched=["genome", "health"])
    block = _wakes_block(_rendered(monkeypatch, home, time.time()))
    for name in names:
        assert any(line.strip().startswith(name + " ") for line in block), f"{name} missing from WAKES"
    undispatched = [l for l in block if l.strip().startswith(("docs ", "pub "))]
    assert all("UNKNOWN" in l and "no dispatch record" in l for l in undispatched)


def test_wakes_are_not_pushed_out_by_other_sections(monkeypatch, tmp_path):
    names = [f"mind-{i:02d}" for i in range(30)]
    home = _site(tmp_path, names)
    text = HEAD + "## verdict\nNEEDS ATTENTION:\n- a\n- b\n- c\n- d\n- e\n"
    text += "## units\n" + "\n".join(f"unit {i}" for i in range(9)) + "\n"
    text += "## signals\nGREEN: 85 of 85\n"
    text += "## wakes\n" + "\n".join(line for _, line, _ in tend_wakes.wakes(home, time.time())) + "\n"
    monkeypatch.setattr(view, "run_tend", lambda: (text, None))
    lines = view.render()
    block = _wakes_block(lines)
    assert len(block) == 30
    assert all(name in " ".join(block) for name in names)
    assert len(lines) <= view.WINDOW_ROWS     # the other sections give way to fit, WAKES does not
    assert "UNITS" not in lines or len([l for l in lines if l.startswith("  unit ")]) < 9


def test_started_record_past_bound_is_stuck_only_while_its_process_lives(tmp_path):
    home = _site(tmp_path, ["senses"], dispatched=[])
    record = tmp_path / "dispatch" / "senses.json"
    old = time.time() - tend_wakes.STUCK_AFTER_S - 60
    record.write_text(json.dumps({"state": "started", "pid": 999999999}))
    os.utime(record, (old, old))
    _, _, stuck_dead = tend_wakes.wakes(home, time.time())[0]
    record.write_text(json.dumps({"state": "started", "pid": os.getpid()}))
    os.utime(record, (old, old))
    _, _, stuck_live = tend_wakes.wakes(home, time.time())[0]
    assert stuck_dead is False
    assert stuck_live is True


def test_a_zombie_record_is_not_a_live_run(tmp_path):
    # kill(pid, 0) succeeds for an unreaped zombie, so a wake killed at its bound read
    # "STUCK" while it ran no work at all. Tend must use the same /proc state rule as
    # process_alive (the dispatch RED), or one record reads live in one view and dead
    # in the other.
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    try:
        time.sleep(0.2)  # let the child exit without being reaped: state Z
        home = _site(tmp_path, ["senses"], dispatched=[])
        record = tmp_path / "dispatch" / "senses.json"
        old = time.time() - tend_wakes.STUCK_AFTER_S - 60
        record.write_text(json.dumps({"state": "started", "pid": pid}))
        os.utime(record, (old, old))
        _, line, stuck = tend_wakes.wakes(home, time.time())[0]
        assert stuck is False, line
        assert "dead-run" in line, line
    finally:
        os.waitpid(pid, 0)


# --- OBSERVER and signal visibility: an UNKNOWN observation must always show its reason ----------

OBSERVED = """# Mishe tending pass 2026-11-11 10:00:00Z  (host up 1h)

## verdict
NEEDS ATTENTION:
- observer failed or partial (exit 1, UNKNOWN lines 1)

## observer
observer window from 2026-11-11T09:00:00Z: exit 1, 0 line(s)
  observation UNKNOWN: journalctl invalid UTF-8 at stream byte 42; raw line saved to /x/invalid.bin
"""


def _render_with(monkeypatch, text):
    monkeypatch.setattr(view, "run_tend", lambda: (text, None))
    return view.render(now=1_800_000_000)


def test_observer_unknown_reason_is_shown_not_trimmed(monkeypatch):
    lines = _render_with(monkeypatch, OBSERVED)
    assert "OBSERVER" in lines
    assert any("observation UNKNOWN: journalctl invalid UTF-8" in l for l in lines)


def test_missing_observer_section_is_shown_as_unknown(monkeypatch):
    lines = _render_with(monkeypatch, CALM)
    i = lines.index("OBSERVER")
    assert "UNKNOWN" in lines[i + 1] and "reason" in lines[i + 1]


def test_non_green_signals_survive_the_five_line_trim(monkeypatch):
    many = "\n".join(f"GREEN{i} line" for i in range(9))
    text = CALM.replace("GREEN: 85 of 85", "STALE (2): s1, s2\nUNKNOWN (1): u1\n" + many)
    lines = _render_with(monkeypatch, text)
    i = lines.index("SIGNALS")
    block = lines[i + 1:i + 1 + 5]
    assert any("STALE (2)" in l for l in block) and any("UNKNOWN (1)" in l for l in block)


def test_stale_signals_are_named_in_the_verdict_note():
    text = CALM.replace("GREEN: 85 of 85", "STALE (4): a, b, c, d\nGREEN: 81 of 85")
    _, secs = view.sections(text)
    v, why = view.verdict_of(secs)
    assert v == "OK" and "4 signal(s) STALE" in why


def test_green_signal_count_is_visible_even_when_signals_block_is_trimmed(monkeypatch):
    many = "\n".join(f"INFO ({i}): descriptive" for i in range(9))
    text = CALM.replace("GREEN: 85 of 85", "RED (2): a, b\nUNKNOWN (1): c\n" + many + "\nGREEN: 85 of 94")
    lines = _render_with(monkeypatch, text)
    assert any("85 of 94 signal(s) GREEN" in l for l in lines[:5])


def test_signal_totals_are_all_in_the_verdict_note():
    text = CALM.replace(
        "GREEN: 85 of 85",
        "RED (2): a, b\nINFO (3, descriptive values, not GREEN or RED): c, d, e\n"
        "OTHER (1, unrecognised state, counted as not GREEN): f=X\nGREEN: 79 of 85\n"
        "accounted: 81 colour, 3 info, 1 other, of 85 registered",
    )
    _, secs = view.sections(text)
    v, why = view.verdict_of(secs)
    assert v == "RED"
    assert "2 signal(s) RED" in why
    assert "79 of 85 signal(s) GREEN" in why
    assert "3 signal(s) INFO" in why
    assert "1 signal(s) OTHER" in why
    assert "accounted: 81 colour, 3 info, 1 other, of 85 registered" in why


def test_info_and_other_counts_are_summed_across_lines():
    text = CALM.replace(
        "GREEN: 85 of 85",
        "RED (2): a, b\nINFO (3, descriptive values): c, d, e\nINFO (5, descriptive values): f\n"
        "OTHER (1, unrecognised state): g=X\nOTHER (2, unrecognised state): h=Y, i=Z\nGREEN: 79 of 85",
    )
    _, secs = view.sections(text)
    _, why = view.verdict_of(secs)
    assert "8 signal(s) INFO" in why
    assert "3 signal(s) OTHER" in why


def test_long_verdict_note_is_wrapped_not_cut(monkeypatch):
    text = CALM.replace(
        "GREEN: 85 of 85",
        "RED (2): a, b\nINFO (3, descriptive values, not GREEN or RED): c, d, e\n"
        "OTHER (1, unrecognised state, counted as not GREEN): f=X\nGREEN: 79 of 85\n"
        "accounted: 81 colour, 3 info, 1 other, of 85 registered",
    )
    lines = _render_with(monkeypatch, text)
    joined = " ".join(l.strip() for l in lines)
    assert "accounted: 81 colour, 3 info, 1 other, of 85 registered" in joined
    assert all(len(l) <= view.WIDTH for l in lines)
    assert not any(l.endswith("…") and "accounted" in l for l in lines)

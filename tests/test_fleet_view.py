"""The fleet window must never show a plant cut off mid-block."""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fleet_view_under_test", REPO / "tools" / "fleet_view.py")
view = importlib.util.module_from_spec(spec)
spec.loader.exec_module(view)


def _site(tmp_path, name, accounts=5):
    home = tmp_path / name
    (home / "engine").mkdir(parents=True)
    (home / "signals").mkdir(parents=True)
    budget = {
        "produced_at": 1_800_000_000,
        "accounts": {f"a{i}": {"state": "FRESH", "windows": {"5h": {"used": 0.1}}} for i in range(accounts)},
    }
    (home / "engine" / "budget.json").write_text(json.dumps(budget))
    (home / "signals" / "budget-free.json").write_text(json.dumps({"value": "GREEN", "reason": "ok"}))
    return home


def _run(monkeypatch, tmp_path, capsys, names, argv=()):
    home = _site(tmp_path, "mishe")
    others = {n: _site(tmp_path, n) for n in names}
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", str(home))
    monkeypatch.setattr(view.plant_lock if hasattr(view, "plant_lock") else __import__("mishe_tauftauf.plant_lock", fromlist=["plant_lock"]), "registry", lambda unit_dir: {n: {"home": str(h)} for n, h in others.items()})
    monkeypatch.setattr(view.plant_lock if hasattr(view, "plant_lock") else __import__("mishe_tauftauf.plant_lock", fromlist=["plant_lock"]), "site_prefix", lambda h: "mishe")
    monkeypatch.setattr(view.time, "time", lambda: 1_800_000_060)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fleet.json").write_text(json.dumps({"plants": list(names)}))
    assert view.main(argv) == 0
    return capsys.readouterr().out.splitlines()


def test_every_shown_plant_is_complete_and_omitted_are_named(monkeypatch, tmp_path, capsys):
    names = [f"plant{i}" for i in range(8)]  # 9 plants x 8-line blocks > 41 rows
    lines = _run(monkeypatch, tmp_path, capsys, names, ["--details"])
    assert len(lines) <= view.MAX_ROWS
    assert all(len(l) <= view.MAX_COLS for l in lines)
    # Last plant header shown must be followed by its budget-free line.
    shown = [l.split()[0] for l in lines if l and not l[0].isspace() and "more plant" not in l and "FLEET" not in l and "UNKNOWN" not in l]
    omitted_line = next(l for l in lines if "more plant(s) omitted" in l)
    omitted = [n.strip() for n in omitted_line.split(":", 1)[1].split(",")]
    assert shown + omitted == ["mishe"] + names
    headers = [l for l in lines if l.startswith("plant") or l.startswith("mishe")]
    for header in headers:
        i = lines.index(header)
        assert any("budget-free signal:" in l for l in lines[i:i + 9])

def test_unreadable_account_shows_its_reason(tmp_path):
    home = tmp_path / "mishe"
    (home / "engine").mkdir(parents=True)
    (home / "signals").mkdir(parents=True)
    budget = {"produced_at": 1_800_000_000, "accounts": {
        "go-a": {"state": "UNREADABLE", "windows": {},
                 "reason": "OMP credential block active; blocked until 2026-12-16T09:43:01Z"}}}
    (home / "engine" / "budget.json").write_text(json.dumps(budget))
    (home / "signals" / "budget-free.json").write_text(json.dumps({"value": "GREEN", "reason": "ok"}))
    lines = view.plant_rows(home, 1_800_000_060)
    go = next(l for l in lines if "go-a" in l)
    assert "UNREADABLE" in go and "blocked until 2026-12-16" in go


def test_shared_accounts_leave_room_for_every_site(monkeypatch, tmp_path, capsys):
    names = [f"plant{i}" for i in range(6)]
    lines = _run(monkeypatch, tmp_path, capsys, names)
    assert sum("a0: FRESH" in row for row in lines) == 1
    assert sum("budget-free signal: UNKNOWN" in row for row in lines) == 7
    assert all(any(row.startswith(name + " ") for row in lines) for name in names)
    assert len(lines) <= view.MAX_ROWS


def test_signal_uses_latest_reason_and_expires(tmp_path):
    home = _site(tmp_path, "mishe")
    store = view.signal_store
    now = 1_800_000_060
    store.register(home, "budget-free", max_age=900, subscribers=(), wake_on="state", now=now)
    for offset, reason in enumerate(("seven routes", "three routes")):
        store.observe(home, "budget-free", "GREEN", now=now + offset, source="fleet-budget", reason=reason)
    assert "GREEN (three routes)" in view.plant_rows(home, now + 2)[-1]
    assert "UNKNOWN" in view.plant_rows(home, now + 902)[-1]

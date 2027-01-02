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
    # Two siblings fit with the pin/wakes/failed-unit rows; the shared accounts still appear
    # once, under the first plant, and every shown site keeps its own budget-free line.
    names = [f"plant{i}" for i in range(2)]
    lines = _run(monkeypatch, tmp_path, capsys, names)
    assert sum("a0: FRESH" in row for row in lines) == 1
    assert sum("budget-free signal: UNKNOWN" in row for row in lines) == 3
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


def _usage_site(tmp_path, usage):
    home = _site(tmp_path, "mishe")
    if usage is not None:
        (home / "engine" / "plant-usage.json").write_text(json.dumps(usage))
    return home


def test_usage_line_names_each_plant_that_burned(tmp_path):
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now,
        "by_plant": {
            "mishe": {"tokens": 83304546, "requests": 511, "last_seen_at": now * 1000},
            "gk": {"tokens": 1200, "requests": 3},
            "tgft": {"tokens": 0, "requests": 0},
        }})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == ["  usage 24h: mishe 83,304,546 tok / 511 req; gk 1,200 tok / 3 req"]


def test_usage_zero_with_last_seen_is_not_read_as_idle(tmp_path):
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now,
        "by_plant": {"mishe": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 3600) * 1000)}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == ["  usage 24h: mishe 0 tok / 0 req; last run 60 min ago"]


def test_usage_sibling_zero_with_last_seen_stays_visible(tmp_path):
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now,
        "by_plant": {
            "mishe": {"tokens": 500, "requests": 2},
            "gk": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 1800) * 1000)},
            "tgft": {"tokens": 0, "requests": 0}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == ["  usage 24h: mishe 500 tok / 2 req; gk 0 tok / 0 req; last run 30 min ago"]


def test_usage_failed_last_seen_scan_is_named_not_silent(tmp_path):
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now, "last_seen_error": "stats db locked",
        "by_plant": {"mishe": {"tokens": 0, "requests": 0}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == ["  usage 24h: mishe 0 tok / 0 req; last_seen UNKNOWN (stats db locked)"]


def test_usage_stale_stats_writer_is_named_over_the_zeros(tmp_path):
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now, "stats_writer_age_s": 2 * 86400,
        "stats_writer_stale": True,
        "by_plant": {"mishe": {"tokens": 0, "requests": 0}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == ["  usage 24h: stats writer STALE (48.0 h ago): "
                    "token use UNKNOWN, zero rows are not idle plants"]


def test_usage_stale_stats_writer_survives_the_width_with_six_dead_plants(tmp_path):
    # Live 2026-12-19: six plants' zero rows plus "last run" ages filled the 170 columns
    # and pushed the stale-writer warning past line()'s cut, so the view showed calm zeros.
    now = 1_800_000_060
    by_plant = {
        "mishe": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 355263) * 1000)},
        "gk": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 875000) * 1000)},
        "rtail": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 1714000) * 1000)},
        "tgft": {"tokens": 0, "requests": 0, "last_seen_at": int((now - 2830000) * 1000)},
        "gbt": {"tokens": 0, "requests": 0},
        "bssh": {"tokens": 0, "requests": 0},
    }
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now, "stats_writer_age_s": 355263,
        "stats_writer_stale": True, "by_plant": by_plant})
    rows = [view.line(r) for r in view.usage_rows(home, "mishe", now)]
    assert "stats writer STALE" in rows[0]
    assert "zero rows are not idle plants" in rows[0]
    assert all("last run" not in r for r in rows)
    assert len(rows[0]) <= view.MAX_COLS


def test_usage_missing_error_or_stale_is_unknown_never_zero(tmp_path):
    now = 1_800_000_060
    missing = _usage_site(tmp_path / "a", None)
    assert view.usage_rows(missing, "mishe", now) == [
        "  usage: UNKNOWN (engine/plant-usage.json missing or unreadable)"]
    errored = _usage_site(tmp_path / "b", {"window": "24h", "observed_at": now, "error": "stats db gone"})
    assert view.usage_rows(errored, "mishe", now) == ["  usage: UNKNOWN (stats db gone)"]
    # The wake-stream totals are independent of the dead stats database: an errored
    # database must not hide them (fleet_budget.publish always attaches wake_usage).
    with_wakes = _usage_site(tmp_path / "d", {
        "window": "24h", "observed_at": now, "error": "stats db gone",
        "wake_usage": {"window_h": 1.0, "observed_at": now, "by_plant": {"mishe": {"tokens": 7, "wakes": 1}}}})
    assert view.usage_rows(with_wakes, "mishe", now) == [
        "  usage: UNKNOWN (stats db gone)",
        "  wake usage 1h: mishe 7 tok"]
    stale = _usage_site(tmp_path / "c", {
        "window": "24h", "observed_at": now - 7200,
        "by_plant": {"mishe": {"tokens": 5, "requests": 1}}})
    assert view.usage_rows(stale, "mishe", now) == [
        "  usage: UNKNOWN (per-plant usage stale or unobserved)"]


def _wakes(home, stamps, *, suffix=".yield.json"):
    (home / "wakes").mkdir(exist_ok=True)
    for role, ns in stamps:
        (home / "wakes" / f"wake-{role}-{ns}{suffix}").write_text("{}")


def test_wake_rate_counts_starts_and_yields_separately(tmp_path):
    now = 1_800_000_000
    home = _site(tmp_path, "mishe")
    _wakes(home, [("docs", int(now * 1e9) - 10**9), ("docs", int(now * 1e9) - 3 * 3600 * 10**9),
                  ("genome", int(now * 1e9) - 20 * 3600 * 10**9), ("genome", int(now * 1e9) + 3 * 86400 * 10**9)])
    # Two start markers per wake key (.prompt.md and .work-start.json) count as one start,
    # and starts with no yield are visible instead of reading as an idle plant.
    _wakes(home, [("builder", int(now * 1e9) - 60 * 10**9),
                  ("builder", int(now * 1e9) - 60 * 10**9)], suffix=".prompt.md")
    _wakes(home, [("builder", int(now * 1e9) - 60 * 10**9)], suffix=".work-start.json")
    _wakes(home, [("builder", int(now * 1e9) - 2 * 3600 * 10**9)], suffix=".prompt.md")
    report, error = view.wake_rate(home, now)
    assert error is None
    assert report["yields"] == {1: 1, 6: 2, 24: 3}   # a future stamp is not evidence
    assert report["starts"] == {1: 1, 6: 2, 24: 2}
    assert report["newest_at"] == now - 1


def test_wake_rate_of_a_missing_directory_is_unknown_not_zero(tmp_path):
    report, error = view.wake_rate(tmp_path / "nowhere", 1_800_000_000)
    assert report == {} and "FileNotFoundError" in error


def test_wakes_row_shows_starts_that_never_yielded(monkeypatch, tmp_path, capsys):
    # 2026-12-24 bssh read "wakes: 39 in 24h (0 in 1h)" while 56 wakes started and failed
    # in the hour: the row must name the starts the plant admitted beside its yields.
    home = _site(tmp_path, "mishe")
    other = _site(tmp_path, "bssh")
    now = 1_800_000_060
    _wakes(other, [("builder", int(now * 1e9) - 20 * 60 * 10**9),
                   ("builder", int(now * 1e9) - 30 * 60 * 10**9)], suffix=".prompt.md")
    _wakes(other, [("builder", int(now * 1e9) - 2 * 3600 * 10**9)])
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", str(home))
    from mishe_tauftauf import plant_lock
    monkeypatch.setattr(plant_lock, "registry", lambda unit_dir: {"bssh": {"home": str(other)}})
    monkeypatch.setattr(plant_lock, "site_prefix", lambda h: "mishe")
    monkeypatch.setattr(view.time, "time", lambda: now)
    monkeypatch.setattr(view, "failed_units", lambda plants: ({}, None))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fleet.json").write_text(json.dumps({"plants": ["bssh"]}))
    assert view.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any("  wakes: 2 started (2 in 6h, 2 in 1h), 1 yielded (1 in 6h, 0 in 1h); "
               "last yield 2.0 h ago" in l for l in lines), lines


def test_failed_units_are_charged_by_unit_prefix(monkeypatch):
    output = ("tgft-producer-budget.service  loaded failed failed Mishe producer budget\n"
              "gk-bot-watch.service loaded failed failed check gk-bot\n"
              "plant-gk-revive.service loaded failed failed revive\n"
              "plant-nobody-revive.service loaded failed failed unregistered\n"
              "stray.service loaded failed failed nobody\n")
    monkeypatch.setattr(view.subprocess, "run", lambda *a, **k: __import__("subprocess").CompletedProcess(a, 0, output, ""))
    names, error = view.failed_units({"mishe": {}, "gk": {}, "tgft": {}})
    assert error is None
    assert names == {"mishe": [], "gk": ["gk-bot-watch.service", "plant-gk-revive.service"],
                     "tgft": ["tgft-producer-budget.service"],
                     "unassigned": ["plant-nobody-revive.service", "stray.service"]}


def test_failed_units_read_failure_is_unknown_never_zero(monkeypatch):
    def boom(*a, **k):
        raise OSError("systemd not reachable")
    monkeypatch.setattr(view.subprocess, "run", boom)
    names, error = view.failed_units({"mishe": {}})
    assert names == {} and "systemd not reachable" in error


def test_pin_names_the_pointer_and_flags_a_stale_record(tmp_path):
    home = _site(tmp_path, "mishe")
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    target = tmp_path / "releases" / "abc123"
    target.mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(target)
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": "abc123def"}))
    assert view.pin_rows(home) == "  pin: abc123 (record says abc123def: STALE record)"
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": "old999"}))
    assert "STALE record" in view.pin_rows(home)
    (home / "runtime" / "current").unlink()
    (home / "health" / "runtime-release.json").unlink()
    assert view.pin_rows(home).startswith("  pin: UNKNOWN")


def test_pin_target_missing_is_dangling_not_running(tmp_path):
    # realpath still names the sha of a deleted release; nothing runs from it.
    home = _site(tmp_path, "mishe")
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    (home / "runtime" / "current").symlink_to(tmp_path / "releases" / "gone12345")
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": "gone12345"}))
    assert view.pin_rows(home) == "  pin: gone12345 (target missing: DANGLING)"


def test_a_failing_plant_is_shown_before_a_calm_one(monkeypatch, tmp_path, capsys):
    # 9 plants do not fit; tgft is last in document order and has failed units, so it must be
    # shown while a calm plant is the one named as omitted (2026-12-13: tgft's 12 failures
    # were the block cut for length).
    names = [f"plant{i}" for i in range(7)]
    home = _site(tmp_path, "mishe")
    others = {n: _site(tmp_path, n) for n in names}
    failed = {"tgft": 3}
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", str(home))
    from mishe_tauftauf import plant_lock
    monkeypatch.setattr(plant_lock, "registry", lambda unit_dir: {n: {"home": str(h)} for n, h in {**others, "tgft": _site(tmp_path, "tgft")}.items()})
    monkeypatch.setattr(plant_lock, "site_prefix", lambda h: "mishe")
    monkeypatch.setattr(view.time, "time", lambda: 1_800_000_060)
    monkeypatch.setattr(view, "failed_units", lambda plants: (
        {p: [f"{p}-producer-a.service"] * failed.get(p, 0) for p in plants}, None))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fleet.json").write_text(json.dumps({"plants": []}))
    assert view.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert any(l.startswith("tgft ") for l in lines)
    assert "  failed units: 3: tgft-producer-a.service, tgft-producer-a.service, tgft-producer-a.service" in lines, lines


def test_every_urgent_sibling_that_fits_is_shown(monkeypatch, tmp_path, capsys):
    # Review finding on a38fa2404: the reservation counted the block being
    # decided, so five urgent siblings that fit together (38 rows) all skipped
    # and a calm local block was kept instead. One urgent sibling (above)
    # cannot show this; five can.
    names = [f"plant{i}" for i in range(5)]
    home = _site(tmp_path, "mishe")
    others = {n: _site(tmp_path, n) for n in names}
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", str(home))
    from mishe_tauftauf import plant_lock
    monkeypatch.setattr(plant_lock, "registry", lambda unit_dir: {n: {"home": str(h)} for n, h in others.items()})
    monkeypatch.setattr(plant_lock, "site_prefix", lambda h: "mishe")
    monkeypatch.setattr(view.time, "time", lambda: 1_800_000_060)
    calls = []

    def failed_once(plants):
        calls.append(plants)
        return {**{p: [f"{p}-producer-a.service"] for p in plants},
                "unassigned": ["stray-a.service", "stray-b.service"]}, None

    monkeypatch.setattr(view, "failed_units", failed_once)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fleet.json").write_text(json.dumps({"plants": list(names)}))
    assert view.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(calls) == 1, calls
    for n in names:
        assert any(l.startswith(f"{n} ") for l in lines), lines
    assert "  failed units unassigned to any plant: 2: stray-a.service, stray-b.service" in lines, lines
    assert len(lines) <= view.MAX_ROWS, lines

def test_a_silent_parked_plant_reads_parked_and_the_read_is_shared(monkeypatch, tmp_path, capsys):
    # nginx2root: every wake path disabled, so its silence is a decision. The view names it
    # parked (as fleet_budget findings already do) from ONE list-unit-files read for the
    # frame, not one systemctl read per silent plant.
    names = ["nginx2root", "quiet"]
    home = _site(tmp_path, "mishe")
    others = {n: _site(tmp_path, n) for n in names}
    for h in others.values():
        _wakes(h, [("steward", 1_700_000_000)])
    monkeypatch.setenv("MISHE_TAUFTAUF_HOME", str(home))
    from mishe_tauftauf import plant_lock
    monkeypatch.setattr(plant_lock, "registry", lambda unit_dir: {n: {"home": str(h)} for n, h in others.items()})
    monkeypatch.setattr(plant_lock, "site_prefix", lambda h: "mishe")
    monkeypatch.setattr(view.time, "time", lambda: 1_800_000_060)
    monkeypatch.setattr(view, "failed_units", lambda plants: ({}, None))
    calls = []

    def fake_parked(plants, *, runner=None):
        calls.append(plants)
        return ({"nginx2root": ["nginx2root-wake-operator.path"]}, None)

    monkeypatch.setattr(view.fleet_budget, "parked_paths", fake_parked)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "fleet.json").write_text(json.dumps({"plants": list(names)}))
    assert view.main([]) == 0
    lines = capsys.readouterr().out.splitlines()
    parked_lines = [l for l in lines if "(parked: wake paths disabled)" in l]
    assert len(calls) == 1, calls
    assert len(parked_lines) == 1 and "none yielded in 24h" in parked_lines[0], lines
    quiet = [l for l in lines if l.startswith("quiet ")]
    block = lines[lines.index(quiet[0]):]
    assert any("none yielded in 24h" in l and "parked" not in l for l in block), block


def test_wake_usage_row_names_the_plants_that_burned():
    now = 1_800_000_060
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "mishe": {"tokens": 83304546, "wakes": 33}, "gk": {"tokens": 1200, "wakes": 6}}}
    assert view.wake_usage_row(wake, now) == "  wake usage 1h: mishe 83,304,546 tok; gk 1,200 tok"


def test_wake_usage_row_shows_dollars_only_for_a_paid_plant():
    # Free-route token counts (mishe, $0.00 in 24 h) must not read as money spent;
    # paid plants (gbt, $1.06) carry their reported cost beside the token count.
    now = 1_800_000_060
    wake = {"window_h": 24.0, "observed_at": now, "by_plant": {
        "mishe": {"tokens": 444_000_000, "wakes": 250, "cost": 0.0},
        "gbt": {"tokens": 70_400_000, "wakes": 38, "cost": 1.061}}}
    assert view.wake_usage_row(wake, now) == \
        "  wake usage 24h: mishe 444,000,000 tok; gbt 70,400,000 tok ($1.06)"


def test_wake_usage_row_names_a_scanned_plant_as_idle_not_missing():
    # A readable zero is a measured quiet plant (tgft 2026-12-19: 0 wakes in the hour).
    # Dropped from the line it read the same as a plant that was never scanned.
    now = 1_800_000_060
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "mishe": {"tokens": 500, "wakes": 2}, "tgft": {"tokens": 0, "wakes": 0}}}
    assert view.wake_usage_row(wake, now) == \
        "  wake usage 1h: mishe 500 tok; idle: tgft 0 tok"


def test_wake_usage_row_zero_tokens_with_wakes_is_not_idle():
    # gbt/gk on 2027-01-02 01:19Z: 7 and 4 wake streams in the hour, all zero usage from
    # 429 quota refusals. Calling that "idle" hides a spent account; name the wakes instead.
    now = 1_800_000_060
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "mishe": {"tokens": 500, "wakes": 2},
        "gbt": {"tokens": 0, "wakes": 7},
        "gk": {"tokens": 0, "wakes": 1},
        "tgft": {"tokens": 0, "wakes": 0}}}
    assert view.wake_usage_row(wake, now) == \
        "  wake usage 1h: mishe 500 tok; no tokens: gbt 0 tok (7 wakes), gk 0 tok (1 wake); idle: tgft 0 tok"


def test_wake_usage_row_is_absent_without_the_record():
    # Older plant-usage files and pinned siblings carry no wake_usage: say nothing, not UNKNOWN.
    assert view.wake_usage_row(None, 1_800_000_060) == ""


def test_wake_usage_row_stale_or_unreadable_is_unknown_not_zero():
    now = 1_800_000_060
    assert view.wake_usage_row({"observed_at": now - 7200, "by_plant": {}}, now) == \
        "  wake usage: UNKNOWN (wake-stream scan stale or unobserved)"
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "mishe": {"tokens": 0, "wakes": 0}, "gone": {"tokens": 0, "wakes": 0, "error": "FileNotFoundError: nope"}}}
    row = view.wake_usage_row(wake, now)
    assert row.startswith("  wake usage 1h: gone UNKNOWN (FileNotFoundError")


def test_wake_usage_row_undecodable_turns_is_unknown_not_zero():
    now = 1_800_000_060
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "bssh": {"tokens": 0, "wakes": 3, "undecodable": 27}}}
    assert view.wake_usage_row(wake, now) == \
        "  wake usage 1h: bssh UNKNOWN (27 undecodable turn(s))"


def test_wake_usage_row_names_the_roles_whose_wakes_never_settled():
    # The token line says which plant burns; this second line says which role of it loses
    # wakes, so a reader does not have to open the wakes directory to find the offender.
    now = 1_800_000_060
    wake = {"window_h": 1.0, "observed_at": now, "by_plant": {
        "bssh": {"tokens": 0, "wakes": 0,
                 "no_yield_by_role": {"builder": 62, "novice": 34, "breaker": 7, "docs": 6, "pub": 1}},
        "gk": {"tokens": 0, "wakes": 0, "no_yield_by_role": {"oracle": 1}}}}
    assert view.wake_usage_row(wake, now).split("\n")[1] == \
        "  wakes with no yield, 24h by role: bssh 110 (builder 62, novice 34, breaker 7, docs 6, +1 role(s)); gk 1 (oracle 1)"


def test_usage_rows_keeps_the_no_yield_line_as_its_own_row(tmp_path):
    # main() runs every row through line(), which replaces newlines with '?' and truncates:
    # a multi-line wake_usage_row folded into one list item lost the second line on screen.
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now,
        "by_plant": {"mishe": {"tokens": 0, "requests": 0}},
        "wake_usage": {"window_h": 1.0, "observed_at": now, "by_plant": {
            "mishe": {"tokens": 500, "wakes": 2, "no_yield_by_role": {"health": 2}}}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == [
        "  usage 24h: mishe 0 tok / 0 req",
        "  wake usage 1h: mishe 500 tok",
        "  wakes with no yield, 24h by role: mishe 2 (health 2)",
    ]
    assert all("\n" not in row for row in rows)


def test_usage_rows_shows_the_24h_wake_dollars_and_keeps_no_yield_once(tmp_path):
    # A plant can spend $0 in the last hour and still carry the day's paid spend; the 24 h
    # wake row is the only place that cost appears. no_yield_by_role is a 24 h count carried
    # by both windows, so it must not be printed twice.
    now = 1_800_000_060
    home = _usage_site(tmp_path, {
        "window": "24h", "observed_at": now,
        "by_plant": {"mishe": {"tokens": 0, "requests": 0}},
        "wake_usage": {"window_h": 1.0, "observed_at": now, "by_plant": {
            "mishe": {"tokens": 500, "wakes": 2, "no_yield_by_role": {"health": 2}},
            "gbt": {"tokens": 0, "wakes": 8}}},
        "wake_usage_24h": {"window_h": 24.0, "observed_at": now, "by_plant": {
            "mishe": {"tokens": 414_146_974, "wakes": 223, "cost": 0.0,
                      "no_yield_by_role": {"health": 2}},
            "gbt": {"tokens": 40_621_342, "wakes": 154, "cost": 0.7541}}}})
    rows = view.usage_rows(home, "mishe", now)
    assert rows == [
        "  usage 24h: mishe 0 tok / 0 req",
        "  wake usage 1h: mishe 500 tok; no tokens: gbt 0 tok (8 wakes)",
        "  wake usage 24h: mishe 414,146,974 tok; gbt 40,621,342 tok ($0.75)",
        "  wakes with no yield, 24h by role: mishe 2 (health 2)",
    ]


def _site_with_release(tmp_path, release_tools):
    releases = tmp_path / "releases" / ("a" * 40)
    (releases / "tools").mkdir(parents=True)
    for name, text in release_tools.items():
        (releases / "tools" / name).write_text(text)
    (tmp_path / "runtime").mkdir(parents=True)
    (tmp_path / "runtime" / "current").symlink_to(releases)
    return tmp_path


def test_reload_target_follows_pin_only_for_release_loaded_copy(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"fleet_view.py": "# pin copy\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "fleet_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    assert view._reload_target(home) == tmp_path / "releases" / ("a" * 40) / "tools" / "fleet_view.py"
    monkeypatch.setattr(view, "__file__", str(REPO / "tools" / "fleet_view.py"))
    assert view._reload_target(home) == REPO / "tools" / "fleet_view.py"


def test_maybe_reexec_keeps_drawing_when_pin_copy_does_not_compile(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"fleet_view.py": "def broken(:\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "fleet_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    stamp = ("placeholder", 0)
    assert view.maybe_reexec(home, stamp) == stamp


def test_maybe_reexec_keeps_drawing_when_probe_copy_fails(tmp_path, monkeypatch):
    home = _site_with_release(tmp_path, {"fleet_view.py": "raise SystemExit(3)\n"})
    loaded = tmp_path / "releases" / ("b" * 40) / "tools" / "fleet_view.py"
    loaded.parent.mkdir(parents=True)
    loaded.write_text("# old copy\n")
    monkeypatch.setattr(view, "__file__", str(loaded))
    stamp = ("placeholder", 0)
    assert view.maybe_reexec(home, stamp) == stamp

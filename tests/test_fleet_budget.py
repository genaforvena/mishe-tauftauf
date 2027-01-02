"""The shared budget view reaches listed siblings, fails closed, and writes nothing else."""
import json
import os
import sqlite3

import pytest

from mishe_tauftauf import fleet_budget, signal_store

NOW = 1_800_000_000.0


def _site(tmp_path, name):
    home = tmp_path / name / ".mishe-tauftauf"
    (home / "signals").mkdir(parents=True)
    return home


def _world(tmp_path, claude="RED", cooling_active=False):
    units, repo = tmp_path / "units", tmp_path / "repo"
    units.mkdir(); repo.mkdir()
    main, sib, other = _site(tmp_path, "main"), _site(tmp_path, "sib"), _site(tmp_path, "other")
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "mishe": {"home": str(main)}, "sib": {"home": str(sib)}, "other": {"home": str(other)}}}))
    (repo / "fleet.json").write_text(json.dumps({
        "plants": ["sib", "ghost"], "mirror_signals": ["budget-claude"], "derived": ["budget-free"]}))
    (main / "engine").mkdir()
    (main / "engine" / "budget.json").write_text(json.dumps({
        "schema": 1, "produced_at": NOW - 10, "accounts": {},
        "free_models": {"omp:x:-": {"free": True, "in_routes": True}},
        "cooling": {"role|omp:x:-": {"active": cooling_active}}}))
    signal_store.register(main, "budget-claude", max_age=900, subscribers=("steward",))
    signal_store.observe(main, "budget-claude", claude, now=NOW - 5, source="t", reason="why")
    return repo, main, units, sib, other


def test_mirror_reaches_only_listed_registered_siblings(tmp_path):
    repo, main, units, sib, other = _world(tmp_path)
    result = fleet_budget.publish(repo, main, units, now=NOW)
    assert result == {"sib": "ok"}
    assert signal_store.read(sib, "budget-claude", now=NOW).value == "RED"
    assert signal_store.read(sib, "budget-free", now=NOW).value == "GREEN"
    assert json.loads((sib / "engine" / "budget.json").read_text())["fleet"]["from"] == "main"
    assert not (other / "engine").exists() and list((other / "signals").iterdir()) == []
    assert signal_store.registry(sib)["budget-claude"]["subscribers"] == []   # mirrors never wake anyone


def test_a_crossed_sibling_binding_is_refused_before_anything_is_written(tmp_path):
    # The registry is the only thing the writer trusts before writing into a sibling. A site
    # that records another prefix (or units naming another home) is the crossed-sync damage
    # plant_lock.guard refuses for sync/doctor; the mirror must refuse it too, and name it.
    repo, main, units, sib, other = _world(tmp_path)
    (units / "sib-arm.service").write_text(f"[Service]\nEnvironment=MISHE_SEED_HOME={other}\n")
    result = fleet_budget.publish(repo, main, units, now=NOW)
    assert result["sib"].startswith("refused: units name")
    assert not (sib / "engine").exists() and list((sib / "signals").iterdir()) == []


def test_a_sibling_whose_site_records_another_prefix_is_refused(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path)
    (sib / "plant.json").write_text(json.dumps({"prefix": "gk"}))
    result = fleet_budget.publish(repo, main, units, now=NOW)
    assert result["sib"] == "refused: site records prefix 'gk', the binding says 'sib'"
    assert not (sib / "engine").exists()


def test_derived_free_is_published_locally_too(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path, cooling_active=True)
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "RED"
    assert signal_store.read(sib, "budget-free", now=NOW).value == "RED"


def test_sibling_budget_free_uses_that_siblings_own_free_roster(tmp_path):
    # tgft 2026-12-24: its roles run only iceman-contributor-free, which was cooling, while
    # another free route kept the source verdict GREEN; the mirror said GREEN and tgft spent
    # ~600 wakes a day on provider 429s. The sibling's own roster decides its reading.
    repo, main, units, sib, _ = _world(tmp_path, cooling_active=True)
    budget = json.loads((main / "engine" / "budget.json").read_text())
    budget["free_models"]["omp:y:-"] = {"free": True, "in_routes": True}
    (main / "engine" / "budget.json").write_text(json.dumps(budget))
    (sib / "engines").mkdir()
    (sib / "engines" / "docs.json").write_text(json.dumps(
        {"engine": "omp", "model": "x", "budget_signal": "budget-free"}))
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "GREEN"
    sig = signal_store.read(sib, "budget-free", now=NOW)
    assert sig.value == "RED"
    assert sig.reason == "all 1 free routes this roster can use are cooling"


def test_sibling_budget_free_keeps_source_verdict_for_untracked_roster(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path)
    (sib / "engines").mkdir()
    (sib / "engines" / "docs.json").write_text(json.dumps(
        {"engine": "omp", "model": "not-in-the-shared-view"}))
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "GREEN"
    assert signal_store.read(sib, "budget-free", now=NOW).value == "GREEN"


def test_sibling_budget_free_reads_routes_table_and_holds_when_its_route_retired(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path, cooling_active=True)
    budget = json.loads((main / "engine" / "budget.json").read_text())
    budget["free_models"]["omp:y:-"] = {"free": True, "in_routes": True}
    budget["retired_models"] = {"omp:x:-": {"in_routes": False, "verdict": "RETIRED"}}
    (main / "engine" / "budget.json").write_text(json.dumps(budget))
    (sib / "engine").mkdir()
    (sib / "engine" / "routes.json").write_text(json.dumps({
        "version": 1, "roles": {"docs": [
            {"engine": "omp", "model": "x", "account": None, "free": True}]}}))
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "GREEN"
    sig = signal_store.read(sib, "budget-free", now=NOW)
    assert sig.value is None and sig.state != signal_store.OK
    assert sig.reason == "no free route this roster can use is selectable"


def test_sibling_budget_free_matches_a_named_account_routes_key(tmp_path):
    # A routed free candidate's account is part of its budget key. Dropping it from the
    # sibling's key set left no tracked route and widened the verdict back to source-wide,
    # so a cooling named-account route read GREEN on another route's capacity.
    repo, main, units, sib, _ = _world(tmp_path)
    budget = json.loads((main / "engine" / "budget.json").read_text())
    budget["free_models"] = {
        "omp:x:go-a": {"free": True, "in_routes": True},
        "omp:y:-": {"free": True, "in_routes": True},
    }
    budget["cooling"] = {"omp:x:go-a": {"active": True, "until": NOW * 1000 + 60000}}
    (main / "engine" / "budget.json").write_text(json.dumps(budget))
    (sib / "engine").mkdir()
    (sib / "engine" / "routes.json").write_text(json.dumps({
        "version": 1, "roles": {"docs": [
            {"engine": "omp", "model": "x", "account": "go-a", "free": True}]}}))
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "GREEN"
    sig = signal_store.read(sib, "budget-free", now=NOW)
    assert sig.value == "RED"
    assert sig.reason == "all 1 free routes this roster can use are cooling"


def test_dead_producer_expires_the_mirror(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path, claude="GREEN")
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(sib, "budget-claude", now=NOW + 10).value == "GREEN"
    late = signal_store.read(sib, "budget-claude", now=NOW + 901)
    assert late.value is None and late.state != signal_store.OK


def test_all_free_routes_cooling_is_red_and_stale_budget_is_unknown(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path, cooling_active=True)
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(sib, "budget-free", now=NOW).value == "RED"
    with pytest.raises(ValueError):
        (main / "engine" / "budget.json").write_text("{}")
        fleet_budget.publish(repo, main, units, now=NOW)
    assert fleet_budget.derive_free({"produced_at": NOW - 5000}, NOW)[0] is None


def test_a_cooling_entry_past_its_until_does_not_read_as_cooled():
    # `active` is the producer's opinion at its write time; budget.json stays fresh for 15 min after
    # that, so a cooldown that expired in between must be judged by `until` (the router's own rule),
    # not by the stale flag, or a free route keeps reading RED after its cooldown ended.
    now = NOW
    budget = {"produced_at": now,
              "free_models": {"omp:a:-": {"free": True, "in_routes": True}},
              "cooling": {"r|omp:a:-": {"active": True, "until": (now - 60) * 1000}}}
    assert fleet_budget.derive_free(budget, now) == ("GREEN", "1 of 1 free routes admit work")


def test_a_retired_free_route_is_not_capacity():
    # budget.json's free row keeps `in_routes: true` for a key retired after the ledger tally
    # (2026-12-14: minimax-m3.1-flash and inkling-2-small were both retired and both counted),
    # and the router never selects a retired key. Counting it made budget-free read GREEN
    # ("1 of 2 free routes admit work") while the only selectable free route was cooling.
    now = NOW
    budget = {"produced_at": now,
              "free_models": {"omp:live:-": {"free": True, "in_routes": True},
                              "omp:dead:-": {"free": True, "in_routes": True}},
              "retired_models": {"omp:dead:-": {"in_routes": False, "verdict": "RETIRED"}},
              "cooling": {"omp:live:-": {"active": True, "until": (now + 3600) * 1000}}}
    assert fleet_budget.derive_free(budget, now) == ("RED", "all 1 free routes are cooling")


def test_unknown_source_signal_mirrors_as_unknown_not_green(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path)
    signal_store.observe_unknown(main, "budget-claude", now=NOW - 1, source="t", reason="no collector")
    fleet_budget.publish(repo, main, units, now=NOW)
    sig = signal_store.read(sib, "budget-claude", now=NOW)
    assert sig.value is None and sig.state != signal_store.OK

def test_a_mirrored_unknown_is_readable_so_the_hold_names_the_cause(tmp_path):
    # observe_unknown leaves .seen alone by design (a failed check is not fresh evidence), but the
    # mirror producer did read the source: without the refresh a sibling that never had an OK
    # observation of this name has no .seen at all, and its hold reason reads "no readable
    # observation" instead of the provider's cause (gk/tgft budget-opencode-go, 2026-12-13).
    repo, main, units, sib, _ = _world(tmp_path)
    signal_store.observe_unknown(main, "budget-claude", now=NOW - 1, source="t", reason="no collector")
    fleet_budget.publish(repo, main, units, now=NOW)
    sig = signal_store.read(sib, "budget-claude", now=NOW)
    assert sig.value is None and sig.state != signal_store.OK
    assert "no collector" in sig.reason


def test_verdict_codes():
    assert fleet_budget.verdict({"a": "ok"})[0] == 0
    assert fleet_budget.verdict({"a": "ok; release isolation: pin starts mishe- units"})[0] == 0
    assert fleet_budget.verdict({"a": "refused: units name another site"})[0] == 2
    assert fleet_budget.verdict({"a": "OSError: x"})[0] == 2
    assert fleet_budget.verdict({})[0] == 3


def test_mirror_names_the_plant_that_burns_the_window(tmp_path, monkeypatch):
    repo, main, units, sib, other = _world(tmp_path)
    usage = {"window": "24h", "observed_at": NOW,
             "by_plant": {"sib": {"tokens": 5, "requests": 2}, "other": {"tokens": 0, "requests": 0}}}
    monkeypatch.setattr(fleet_budget, "plant_usage", lambda now, db_path=None, unit_dir=None: usage)
    fleet_budget.publish(repo, main, units, now=NOW)
    copy = json.loads((sib / "engine" / "budget.json").read_text())
    assert copy["plant_usage"] == usage


def test_usage_is_bucketed_by_plant_not_by_cwd_suffix():
    plants = {"mishe": {"home": "/h/mishe-tauftauf/.mishe-tauftauf"},
              "gk": {"home": "/h/grainneukeln/.mishe-tauftauf"},
              "tgft": {"home": "/h/finest-tunes/.mishe-tauftauf"}}
    rows = {"-mishe-tauftauf": {"tokens": 10, "requests": 1},
            "-gk-novice-test": {"tokens": 3, "requests": 2},
            "-grainneukeln-output": {"tokens": 4, "requests": 1},
            "-tmp": {"tokens": 1, "requests": 1}}
    assert fleet_budget._by_plant(rows, plants) == {
        "mishe": {"tokens": 10, "requests": 1},
        "gk": {"tokens": 7, "requests": 3},
        "tgft": {"tokens": 0, "requests": 0},
        "unassigned": {"-tmp": {"tokens": 1, "requests": 1}}}


def test_a_label_matches_only_at_a_path_boundary():
    plants = {"mishe": {"home": "/h/mishe-tauftauf/.mishe-tauftauf"}}
    rows = {"-mishe2-tmp": {"tokens": 2, "requests": 1},
            "-mishe-tauftauf-shell": {"tokens": 3, "requests": 1}}
    assert fleet_budget._by_plant(rows, plants) == {
        "mishe": {"tokens": 3, "requests": 1},
        "unassigned": {"-mishe2-tmp": {"tokens": 2, "requests": 1}}}


def test_a_folder_matching_two_plants_labels_is_unassigned():
    # "-gk-novice" matches gk's "-gk" and another plant's "-gk-novice": charging it to
    # either would name the wrong plant as the one that burned the window.
    plants = {"gk": {"home": "/h/grainneukeln/.mishe-tauftauf"},
              "other": {"home": "/h/gk-novice/.mishe-tauftauf"}}
    rows = {"-gk-novice-test": {"tokens": 5, "requests": 1},
            "-gk-output": {"tokens": 2, "requests": 1}}
    assert fleet_budget._by_plant(rows, plants) == {
        "gk": {"tokens": 2, "requests": 1},
        "other": {"tokens": 0, "requests": 0},
        "unassigned": {"-gk-novice-test": {"tokens": 5, "requests": 1}}}


def test_two_labels_of_one_plant_still_attribute():
    # The main plant is named by its unit prefix and its directory; both labels agree.
    plants = {"mishe": {"home": "/h/mishe-tauftauf/.mishe-tauftauf"}}
    rows = {"-mishe-tauftauf-shell": {"tokens": 3, "requests": 1}}
    assert fleet_budget._by_plant(rows, plants) == {"mishe": {"tokens": 3, "requests": 1}}


def test_usage_without_a_registry_has_no_plant_names():
    rows = {"-mishe-tauftauf": {"tokens": 10, "requests": 1}}
    assert fleet_budget._by_plant(rows, {}) == {"unassigned": {"-mishe-tauftauf": {"tokens": 10, "requests": 1}}}


def test_unreadable_usage_is_a_reason_not_an_idle_plant(tmp_path):
    usage = fleet_budget.plant_usage(NOW, db_path=tmp_path / "missing" / "stats.db")
    assert "by_plant" not in usage and usage.get("error")


def _stats_db(tmp_path, rows):
    """A stats DB with the columns the boundary reads, one row per (folder, timestamp, tokens)."""
    db = tmp_path / "stats.db"
    con = sqlite3.connect(db)
    con.execute(
        """CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_file TEXT NOT NULL, entry_id TEXT NOT NULL,
            folder TEXT NOT NULL, model TEXT NOT NULL, provider TEXT NOT NULL, api TEXT NOT NULL,
            timestamp INTEGER NOT NULL, duration INTEGER, ttft INTEGER, stop_reason TEXT NOT NULL,
            error_message TEXT, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
            cache_read_tokens INTEGER NOT NULL, cache_write_tokens INTEGER NOT NULL,
            total_tokens INTEGER NOT NULL, premium_requests REAL NOT NULL, cost_input REAL NOT NULL,
            cost_output REAL NOT NULL, cost_cache_read REAL NOT NULL, cost_cache_write REAL NOT NULL,
            cost_total REAL NOT NULL, cost_no_cache_input REAL, cost_unpriced INTEGER NOT NULL DEFAULT 0,
            agent_type TEXT NOT NULL DEFAULT 'main', UNIQUE(session_file, entry_id))""")
    for n, (folder, stamp, tokens) in enumerate(rows):
        con.execute(
            "INSERT INTO messages (session_file, entry_id, folder, model, provider, api, timestamp,"
            " stop_reason, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,"
            " total_tokens, premium_requests, cost_input, cost_output, cost_cache_read,"
            " cost_cache_write, cost_total) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"s{n}", f"e{n}", folder, "m", "p", "a", stamp, "stop", tokens, 0, 0, 0, tokens,
             0, 0, 0, 0, 0, 0))
    con.commit()
    con.close()
    return db


def test_a_zero_window_carries_last_seen_so_it_is_not_read_as_idle(tmp_path):
    # Spend recorded under a folder no label maps: the 24 h window is zero for the plant, but
    # its newest row says it ran, so the zero is a mapping question, not an idle plant.
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    now = 1_800_000_000.0
    db = _stats_db(tmp_path, [("-sib-elsewhere", int((now - 2 * 86400) * 1000), 7)])
    usage = fleet_budget.plant_usage(now, db_path=db, unit_dir=units)
    assert usage["by_plant"]["sib"] == {"tokens": 0, "requests": 0,
                                       "last_seen_at": int((now - 2 * 86400) * 1000)}


def test_last_seen_survives_a_stats_table_larger_than_one_capped_read(tmp_path):
    # 10001 rows for another folder precede one old row for the plant: a newest-N scan would
    # never reach it and read the plant as UNKNOWN, while the per-plant aggregate still does.
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    now = 1_800_000_000.0
    floor = int((now - 40 * 86400) * 1000)
    rows = [("-busy", floor + n, 1) for n in range(10001)]
    rows.append(("-sib-elsewhere", floor, 7))
    db = _stats_db(tmp_path, rows)
    usage = fleet_budget.plant_usage(now, db_path=db, unit_dir=units)
    assert usage["by_plant"]["sib"]["last_seen_at"] == floor


def test_last_seen_is_absent_when_the_scan_cannot_read(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    db = _stats_db(tmp_path, [])
    usage = fleet_budget.plant_usage(1_800_000_000.0, db_path=db, unit_dir=units)
    assert usage["by_plant"]["sib"] == {"tokens": 0, "requests": 0}


def test_a_dead_stats_writer_is_named_not_shown_as_an_idle_plant(tmp_path):
    # The omp one-shot engine runs --no-session, so stats.db stopped receiving rows on
    # 2026-12-12 while this plant kept running wakes. The per-plant zeros are then a dead
    # writer, not idleness, and the usage row must say which.
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    now = 1_800_000_000.0
    db = _stats_db(tmp_path, [("-sib", int((now - 30 * 86400) * 1000), 7)])
    usage = fleet_budget.plant_usage(now, db_path=db, unit_dir=units)
    assert usage["stats_writer_age_s"] == 30 * 86400
    assert usage["stats_writer_stale"] is True
    assert "stats_writer_error" not in usage


def test_a_recent_stats_row_is_not_read_as_a_dead_writer(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    now = 1_800_000_000.0
    db = _stats_db(tmp_path, [("-sib", int((now - 60) * 1000), 7)])
    usage = fleet_budget.plant_usage(now, db_path=db, unit_dir=units)
    assert usage["stats_writer_age_s"] == 60
    assert usage["stats_writer_stale"] is False

def test_a_bare_plant_usage_reads_the_default_registry(tmp_path, monkeypatch):
    # A bare plant_usage(now) call must read the default unit dir like wake_usage does;
    # with an empty registry it reported a mapped 30-day-old row as UNKNOWN instead of STALE.
    home = tmp_path / "home"
    units = home / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "sib": {"home": str(tmp_path / "sib" / ".mishe-tauftauf")}}}))
    monkeypatch.setenv("HOME", str(home))
    now = 1_800_000_000.0
    db = _stats_db(tmp_path, [("-sib", int((now - 30 * 86400) * 1000), 7)])
    usage = fleet_budget.plant_usage(now, db_path=db)
    assert usage["stats_writer_age_s"] == 30 * 86400
    assert usage["stats_writer_stale"] is True



def test_the_local_usage_copy_is_written_for_the_view(tmp_path, monkeypatch):
    # The budget view reads this file: engine/budget.json comes from the budget producer and
    # never carries per-plant usage, so without the local copy the reader cannot see who burns.
    repo, main, units, sib, _ = _world(tmp_path)
    usage = {"window": "24h", "observed_at": NOW, "by_plant": {"sib": {"tokens": 5, "requests": 2}}}
    monkeypatch.setattr(fleet_budget, "plant_usage", lambda now, db_path=None, unit_dir=None: usage)
    fleet_budget.publish(repo, main, units, now=NOW)
    assert json.loads((main / "engine" / "plant-usage.json").read_text()) == usage


def _colliding_release(sib):
    """A sibling pin that starts the main plant's wake and next-due units."""
    release = sib.parent / "release"
    pkg = release / "src" / "mishe_tauftauf"
    pkg.mkdir(parents=True)
    (pkg / "units.py").write_text('MARKER = "# sib-generated: sibling runtime"\n', encoding="utf-8")
    (pkg / "release_promotion.py").write_text(
        "args = argparse.Namespace(command='sync', prefix='sib')\n", encoding="utf-8")
    (pkg / "wake.py").write_text(
        'cmd = ["systemctl", "--user", "start", "--no-block", f"mishe-wake@{role}.service"]\n',
        encoding="utf-8")
    (pkg / "arm.py").write_text(
        'def timer_base(prefix):\n    return f"mishe-next-due-{tag}"\n', encoding="utf-8")
    (sib / "runtime").mkdir()
    (sib / "runtime" / "current").symlink_to(release, target_is_directory=True)


def test_a_sibling_pin_that_starts_our_units_is_a_carried_finding(tmp_path):
    # The mirror is what the sibling's roles need, so it is still written; the pin that
    # would run its wakes in our slice is named in the copy and in the verdict text.
    repo, main, units, sib, _ = _world(tmp_path)
    _colliding_release(sib)
    result = fleet_budget.publish(repo, main, units, now=NOW)
    assert result["sib"].startswith("ok; release isolation:") and "starts our mishe-* units" in result["sib"]
    assert fleet_budget.verdict(result)[0] == 0
    copy = json.loads((sib / "engine" / "budget.json").read_text())
    assert "starts our mishe-* units" in copy["fleet"]["release_isolation"]

def test_a_repaired_sibling_pin_stops_being_named(tmp_path):
    # A finding is a reading of the pin now, not a record: once the sibling promotes a clean
    # release the next mirror must drop it, or the copy keeps naming a fault that is gone.
    repo, main, units, sib, _ = _world(tmp_path)
    _colliding_release(sib)
    assert "release isolation" in fleet_budget.publish(repo, main, units, now=NOW)["sib"]
    clean = sib.parent / "clean"
    (clean / "src" / "mishe_tauftauf").mkdir(parents=True)
    (sib / "runtime" / "current").unlink()
    (sib / "runtime" / "current").symlink_to(clean, target_is_directory=True)
    assert fleet_budget.publish(repo, main, units, now=NOW + 300) == {"sib": "ok"}
    assert "release_isolation" not in json.loads((sib / "engine" / "budget.json").read_text())["fleet"]


def test_a_clean_sibling_pin_carries_no_finding(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path)
    assert fleet_budget.publish(repo, main, units, now=NOW) == {"sib": "ok"}
    assert "release_isolation" not in json.loads((sib / "engine" / "budget.json").read_text())["fleet"]


def test_release_isolation_judges_only_the_listed_plant(tmp_path):
    # "other" is bound and its pin collides, but fleet.json does not list it: the writer
    # must not name a neighbour it never mirrors into.
    repo, main, units, sib, other = _world(tmp_path)
    _colliding_release(other)
    registry = {"mishe": {"home": str(main)}, "sib": {"home": str(sib)}, "other": {"home": str(other)}}
    config = {"plants": ["sib"]}
    assert fleet_budget.release_isolation_problems(main, registry, config) == {}
    config = {"plants": ["sib", "other"]}
    found = fleet_budget.release_isolation_problems(main, registry, config)
    assert set(found) == {"other"} and "starts our mishe-* units" in found["other"]


def _wake_stream(home, stamp, turns):
    """Write one wake stream with ``turns`` assistant usage records at ``stamp``."""
    wakes = home / "wakes"
    wakes.mkdir(parents=True, exist_ok=True)
    lines = []
    for n in range(turns):
        lines.append(json.dumps({"type": "message_end", "message": {
            "role": "assistant", "provider": "opencode-go", "model": "m", "responseId": f"r{n}",
            "completedAt": stamp * 1000, "usage": {"input": 10, "output": 5, "cacheRead": 100,
                                                   "cacheWrite": 0, "cost": {"total": 0}}}}
        ))
    stream = wakes / f"wake-role-{int(stamp * 1e9)}.prompt.out.jsonl"
    stream.write_text("\n".join(lines) + "\n")
    os.utime(stream, (stamp, stamp))


def test_wake_usage_names_the_plant_that_burned_from_the_wake_streams(tmp_path):
    # stats.db stops advancing (--no-session), so the wake streams are the only per-wake
    # usage left: each message_end's input+output+cache counters are summed per plant.
    units = tmp_path / "units"
    units.mkdir()
    busy, quiet = tmp_path / "busy" / ".mishe-tauftauf", tmp_path / "quiet" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "busy": {"home": str(busy)}, "quiet": {"home": str(quiet)}}}))
    now = 1_800_000_000.0
    _wake_stream(busy, now - 60, turns=2)
    _wake_stream(quiet, now - 60, turns=0)
    usage = fleet_budget.wake_usage(now, hours=1, unit_dir=units)
    assert usage["by_plant"]["busy"] == {"tokens": 2 * 115, "wakes": 1,
                                         "cache_read": 200, "input": 20, "output": 10, "cache_write": 0,
                                         "cost": 0.0}
    assert usage["by_plant"]["quiet"] == {"tokens": 0, "wakes": 1}


def test_wake_usage_sums_reported_cost_so_free_and_paid_plants_are_told_apart(tmp_path):
    # 2027-01-01: mishe burned 444M tok/24 h for $0.00 (all free routes) while gbt spent
    # $1.06 on 70M tok. A token-only view points at the wrong plant, so the same turns
    # carry their provider-reported cost.
    units = tmp_path / "units"
    units.mkdir()
    paid, free = tmp_path / "paid" / ".mishe-tauftauf", tmp_path / "free" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {
        "paid": {"home": str(paid)}, "free": {"home": str(free)}}}))
    now = 1_800_000_000.0
    for home, cost in ((paid, 0.35), (free, 0.0)):
        wakes = home / "wakes"
        wakes.mkdir(parents=True)
        turn = {"type": "message_end", "message": {
            "role": "assistant", "provider": "opencode-go", "model": "m", "responseId": "r",
            "completedAt": (now - 60) * 1000,
            "usage": {"input": 10, "output": 5, "cacheRead": 100, "cacheWrite": 0,
                      "cost": {"total": cost}}}}
        stream = wakes / f"wake-role-{int((now - 60) * 1e9)}.prompt.out.jsonl"
        stream.write_text(json.dumps(turn) + "\n")
        os.utime(stream, (now - 60, now - 60))
    usage = fleet_budget.wake_usage(now, hours=1, unit_dir=units)
    assert usage["by_plant"]["paid"]["cost"] == 0.35
    assert usage["by_plant"]["free"]["cost"] == 0.0


def test_wake_usage_ignores_streams_outside_the_window(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    home = tmp_path / "a" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"a": {"home": str(home)}}}))
    now = 1_800_000_000.0
    _wake_stream(home, now - 3 * 3600, turns=1)
    row = fleet_budget.wake_usage(now, hours=1, unit_dir=units)["by_plant"]["a"]
    assert (row["tokens"], row["wakes"]) == (0, 0)
    # The no-yield tally has its own 24 h window, so this 3 h old stream is still counted there.
    assert row["no_yield_by_role"] == {"role": 1}


def test_wake_usage_counts_only_turns_inside_the_window(tmp_path):
    # A stream's mtime is its last write, not when its turns ran: a wake that spans the
    # window boundary must not contribute tokens spent before it started.
    units = tmp_path / "units"
    units.mkdir()
    home = tmp_path / "a" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"a": {"home": str(home)}}}))
    now = 1_800_000_000.0
    wakes = home / "wakes"
    wakes.mkdir(parents=True)
    stream = wakes / f"wake-role-{int((now - 60) * 1e9)}.prompt.out.jsonl"
    turn = {"type": "message_end", "message": {
        "role": "assistant", "provider": "opencode-go", "model": "m", "responseId": "r",
        "completedAt": (now - 3 * 3600) * 1000,
        "usage": {"input": 10, "output": 5, "cacheRead": 100, "cacheWrite": 0, "cost": {"total": 0}}}}
    stream.write_text(json.dumps(turn) + "\n")
    os.utime(stream, (now - 60, now - 60))
    row = fleet_budget.wake_usage(now, hours=1, unit_dir=units)["by_plant"]["a"]
    assert row == {"tokens": 0, "wakes": 1}


def test_wake_usage_sums_only_turns_inside_the_window(tmp_path):
    # A stream touched recently can hold turns from before the window: only the in-window
    # ones are summed. The 2 h old stream is not opened at all (its mtime is outside).
    units = tmp_path / "units"
    units.mkdir()
    home = tmp_path / "a" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"a": {"home": str(home)}}}))
    now = 1_800_000_000.0
    _wake_stream(home, now - 30, turns=1)
    _wake_stream(home, now - 2 * 3600, turns=1)
    row = fleet_budget.wake_usage(now, hours=1, unit_dir=units)["by_plant"]["a"]
    assert (row["tokens"], row["wakes"]) == (115, 1)


def test_wake_usage_unreadable_site_is_an_error_not_idle(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"gone": {"home": str(tmp_path / "gone")}}}))
    usage = fleet_budget.wake_usage(1_800_000_000.0, unit_dir=units)
    assert "error" in usage["by_plant"]["gone"]
    assert usage["by_plant"]["gone"]["tokens"] == 0


def test_wake_usage_counts_undecodable_turns_instead_of_reading_idle(tmp_path):
    # A provider error turn carries a usage block but no response id: decode raises
    # Uncountable, and dropping it made bssh read 0 tokens while 27 assistant turns ran.
    units = tmp_path / "units"
    units.mkdir()
    home = tmp_path / "a" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"a": {"home": str(home)}}}))
    now = 1_800_000_000.0
    _wake_stream(home, now - 60, turns=1)
    wakes = home / "wakes"
    stream = wakes / "wake-role-1799999930000000000.prompt.out.jsonl"
    stream.write_text(json.dumps({"type": "message_end", "message": {
        "role": "assistant", "provider": "nvidia", "model": "m", "stopReason": "error",
        "completedAt": (now - 60) * 1000,
        "usage": {"input": 0, "output": 0, "cacheRead": 7, "cacheWrite": 0}}}) + "\n")
    os.utime(stream, (now - 60, now - 60))
    row = fleet_budget.wake_usage(now, hours=1, unit_dir=units)["by_plant"]["a"]
    assert row["undecodable"] == 1
    assert row["tokens"] == 115 and row["wakes"] == 2



def test_wake_usage_names_the_roles_whose_wakes_never_settled(tmp_path):
    # A plant can yield every hour and still lose most of its wakes: a stream with no
    # yield receipt and no work record is a wake the harness never settled, and the role
    # in its key says which one to fix (bssh 2026-12-16: 109 of 199 starts, 62 builder).
    units = tmp_path / "units"
    units.mkdir()
    home = tmp_path / "a" / ".mishe-tauftauf"
    (units / "mishe-plants.json").write_text(json.dumps({"plants": {"a": {"home": str(home)}}}))
    now = 1_800_000_000.0
    wakes = home / "wakes"
    wakes.mkdir(parents=True)

    def stream(key):
        path = wakes / f"{key}.prompt.out.jsonl"
        path.write_text("")
        os.utime(path, (now - 7200, now - 7200))

    stream(f"wake-builder-{int((now - 7200) * 1e9)}")
    stream(f"wake-builder-{int((now - 7300) * 1e9)}")
    stream(f"wake-field-review-{int((now - 7400) * 1e9)}")   # a dash in the role still reads
    settled = f"wake-builder-{int((now - 7500) * 1e9)}"
    stream(settled)
    (wakes / f"{settled}.work.json").write_text("{}")
    stream(f"wake-builder-{int((now - 600) * 1e9)}")         # inside the grace: not failed yet
    stream(f"wake-builder-{int((now - 25 * 3600) * 1e9)}")   # outside the 24 h window
    row = fleet_budget.wake_usage(now, hours=1, unit_dir=units)["by_plant"]["a"]
    assert row["no_yield_by_role"] == {"builder": 2, "field-review": 1}, row

# --- per-plant fleet findings (charter step 2) ---

def _yield_file(home, stamp):
    wakes = home / "wakes"
    wakes.mkdir(parents=True, exist_ok=True)
    (wakes / f"wake-steward-{int(stamp * 1e9)}.yield.json").write_text("{}")


def _probe_sample(home, stamp):
    operator = home / "operator"
    operator.mkdir(parents=True, exist_ok=True)
    (operator / "dual-probe.jsonl").write_text(json.dumps({"at": stamp, "phase": "root"}) + "\n")


class _R:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


def _git_or_fake(runner, head_sha, unreleased_times):
    """Wrap a systemctl runner: answer git reads for the pin-age leg, defer the rest."""
    def wrapped(argv, **kw):
        if argv and argv[0] == "git":
            if "rev-parse" in argv:
                return _R(head_sha + "\n")
            if "merge-base" in argv:
                return _R("")
            if "log" in argv:
                return _R("\n".join(str(t) for t in unreleased_times) + "\n")
            return _R("", returncode=1)
        return runner(argv, **kw)
    return wrapped


def _fake_systemctl(units="", probes=None, unit_files="", revives=None):
    """A runner for the reads: failed-unit rows, probe/revive ``show`` rows, unit-file rows.

    ``probes``/``revives`` map a unit name to (ActiveState, ConditionResult); omitted means
    every plant's probe and revive timer is installed and active, so a test names a dead
    one explicitly. A unit not in the mapping is unknown to systemd (not-found), as a plant
    that never installed one. ``unit_files`` is the ``list-unit-files`` table: by default no
    wake path is listed, so no plant is parked and a test names parking explicitly.
    """
    def runner(argv, **kw):
        if "show" in argv:
            wanted = [a for a in argv if a.endswith("-dual-probe.service") or a.endswith("-revive.timer")]
            blocks = []
            for unit in wanted:
                table = revives if unit.endswith("-revive.timer") else probes
                if table is None:
                    load, state, condition = "loaded", "active", "yes"
                elif unit in table:
                    load, (state, condition) = "loaded", table[unit]
                else:
                    load, state, condition = "not-found", "inactive", "no"
                blocks.append(f"Id={unit}\nLoadState={load}\nActiveState={state}\n"
                              f"ConditionResult={condition}")
            return _R("\n\n".join(blocks))
        if "list-unit-files" in argv:
            return _R(unit_files)
        return _R(units)
    return runner


def _fleet_home(tmp_path, name, yields=()):
    """A plant site with its yields and a live probe's fresh sample.

    The probe sample is written here because a real plant's probe writes one every second:
    a site without one is the dead-probe case, and each test that wants it writes its own.
    """
    home = tmp_path / name / ".mishe-tauftauf"
    home.mkdir(parents=True)
    for s in yields:
        _yield_file(home, s)
    _probe_sample(home, NOW - 2)
    return home


def test_fleet_findings_green_when_every_plant_yielded_and_no_failed_units(tmp_path):
    now = NOW
    a = _fleet_home(tmp_path, "a", yields=[now - 60])
    b = _fleet_home(tmp_path, "b", yields=[now - 3600])
    findings = fleet_budget.fleet_findings(now, plants={"a": str(a), "b": str(b)}, runner=_fake_systemctl(""))
    assert findings == []
    assert fleet_budget.fleet_verdict(findings)[0] == 0


def test_fleet_findings_name_role_without_budget_signal(tmp_path):
    # A role config without budget_signal falls back to the aggregate budget signal:
    # a paid role waits on unrelated account alerts, and a free role waits on paid accounts.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "builder.json").write_text(json.dumps({"engine": "codex", "model": "gpt-6-luna"}))
    (engines / "novice.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/subq-savant-1.4-free"}))
    (engines / "docs.json").write_text(json.dumps(
        {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-codex"}))
    signal_store.register(home, "budget-codex", max_age=900)
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert any("role 'builder' (paid role" in f and "no budget_signal" in f for f in findings), findings
    assert any("role 'novice' (free-model role" in f and "no budget_signal" in f for f in findings), findings
    assert not any("'docs'" in f for f in findings), findings


def test_fleet_findings_name_budget_signal_the_site_does_not_register(tmp_path):
    # 2026-12-20: bssh's four free-model roles name budget-free, but its registry never had
    # it registered and only a fleet mirror would write it -- bssh is outside fleet.json.
    # owed._budget_gate then read "not registered"; a free-model role still admits on a free
    # route with a slot (owed ORs the gate with has_free_route), so the message must not
    # claim its spontaneous wakes are held, while a paid role's really are.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "builder.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/subq-savant-1.4-free", "budget_signal": "budget-free"}))
    (engines / "docs.json").write_text(json.dumps(
        {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-absent"}))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    free_line = next(f for f in findings if "role 'builder' (free-model role" in f)
    assert "'budget-free'" in free_line and "does not register" in free_line, findings
    assert "spontaneous wakes still admit on a free route" in free_line, free_line
    paid_line = next(f for f in findings if "role 'docs' (paid role" in f)
    assert "spontaneous wakes wait with no producer" in paid_line, paid_line
    # Registering the signal clears the finding: the role's gate can then read a producer.
    signal_store.register(home, "budget-free", max_age=900)
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert not any("'builder'" in f for f in findings), findings


def test_fleet_findings_group_roles_sharing_a_budget_signal(tmp_path):
    # 2026-12-23: bssh's four free-model roles naming budget-free each repeated the same
    # 295-char sentence, crowding every other plant out of the fleet detail. One finding
    # per (signal, kind, engine, model) names every role in it.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    for role in ("breaker", "builder", "docs", "novice"):
        (engines / f"{role}.json").write_text(json.dumps(
            {"engine": "omp", "model": "opencode-go/subq-savant-1.4-free",
             "budget_signal": "budget-free"}))
    (engines / "speaker.json").write_text(json.dumps(
        {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-free"}))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    lines = [f for f in findings if "budget-free" in f]
    assert len(lines) == 2, lines
    free_line = next(f for f in lines if "free-model role" in f)
    for role in ("breaker", "builder", "docs", "novice"):
        assert repr(role) in free_line, (role, free_line)
    assert free_line.count("does not register") == 1, free_line
    paid_line = next(f for f in lines if "paid role" in f)
    assert "'speaker'" in paid_line and "spontaneous wakes wait with no producer" in paid_line


def test_fleet_findings_ignore_role_config_copies(tmp_path):
    # 2026-12-25: engines/ also holds timestamped copies of old role configs
    # (docs.json.pre-20261130T174113Z.json). A bare *.json glob judged them as live
    # roles and reported phantom roles naming budget-claude; only ROLE.json is a role.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "docs.json").write_text(json.dumps(
        {"engine": "claude", "model": "claude-haiku-5-5", "budget_signal": "budget-wide"}))
    (engines / "docs.json.pre-20261130T174113Z.json").write_text(json.dumps(
        {"engine": "claude", "model": "claude-haiku-5-5", "budget_signal": "budget-absent"}))
    (engines / "novice.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/subq-savant-1.4-free",
         "budget_signal": "budget-free"}))
    (engines / "novice.json.pre-20261211T1336Z.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/ghost-free", "budget_signal": "budget-free"}))
    signal_store.register(home, "budget-wide", max_age=900)
    # The copy's model must not enter the sibling's free roster either.
    keys = fleet_budget.sibling_free_keys(home)
    assert keys == {"claude:claude-haiku-5-5:-", "omp:opencode-go/subq-savant-1.4-free:-"}, keys
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert not any("pre-" in f for f in findings), findings
    assert not any("'docs'" in f for f in findings), findings
    assert any("role 'novice'" in f for f in findings), findings


def test_fleet_findings_name_registered_budget_signal_that_went_stale(tmp_path):
    # 2026-12-23: rtail is outside fleet.json, so no mirror refreshes its budget signals;
    # budget-codex read UNKNOWN since 2026-12-16 while its codex roles kept waking and
    # dying on the shared spent window. A registered signal that was observed and has
    # since expired is a dead gate and must be named, grouped by shared gate.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    for role in ("operator", "rerun", "scout"):
        (engines / f"{role}.json").write_text(json.dumps(
            {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-codex"}))
    signal_store.register(home, "budget-codex", max_age=900)
    (home / "signals" / "budget-codex.json").write_text(json.dumps(
        {"state": "UNKNOWN", "value": None, "observed_at": now - 7 * 86400,
         "reason": "expired after 900s without observation", "rev": 2}))
    (home / "signals" / "budget-codex.seen").touch()
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    line = next(f for f in findings if "budget-codex" in f and "reads UNKNOWN" in f)
    for role in ("operator", "rerun", "scout"):
        assert repr(role) in line, (role, line)
    assert "last observed 7.0 d ago" in line and "no producer" in line, line
    assert line.count("reads UNKNOWN") == 1, line


def test_fleet_findings_live_producer_reporting_unknown_is_not_a_dead_gate(tmp_path):
    # 2026-12-31: mishe's budget-codex reads UNKNOWN because codex-a quota is spent (resets
    # 01 Jan), while its producer beats every ~5 min. A live producer reporting the world is
    # not a dead gate: fleet-budget must not say "no producer" nor redden on it. Once the
    # beat stops, the dead gate is named again.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "docs.json").write_text(json.dumps(
        {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-codex"}))
    signal_store.register(home, "budget-codex", max_age=900)
    (home / "signals" / "budget-codex.json").write_text(json.dumps(
        {"state": "UNKNOWN", "value": None, "observed_at": now - 8 * 3600,
         "reason": "codex-a account state 'STALE'", "rev": 2}))
    (home / "signals" / "budget-codex.seen").touch()
    ran = home / "signals" / "budget-codex.ran"
    ran.touch()
    os.utime(ran, (now - 60, now - 60))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert not any("budget-codex" in f for f in findings), findings
    os.utime(ran, (now - 3600, now - 3600))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert any("budget-codex" in f and "no producer" in f for f in findings), findings


def test_fleet_findings_paid_role_with_free_route_does_not_claim_wakes_wait(tmp_path, monkeypatch):
    # A role config naming a paid engine can still be routed through a free candidate in
    # routes.json; owed ORs the budget gate with has_free_route, so its spontaneous wakes
    # still admit even when the named gate is dead.
    from mishe_tauftauf import budget_producer, engine_router
    monkeypatch.setattr(engine_router, "credential_available", lambda *a, **k: True)
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "docs.json").write_text(json.dumps(
        {"engine": "codex", "model": "gpt-6-luna", "budget_signal": "budget-codex"}))
    engine = home / "engine"
    engine.mkdir()
    (engine / "routes.json").write_text(json.dumps({
        "version": 1, "roles": {"docs": [
            {"engine": "omp", "model": "opencode-go/iceman-contributor-free",
             "account": None, "free": True}]}}))
    (engine / "budget.json").write_text(json.dumps({
        "schema": budget_producer.SCHEMA, "produced_at": now,
        "free_models": {"omp:opencode-go/iceman-contributor-free:-": {
            "free": True, "in_routes": True, "verdict": "FREE", "observed_at": now}}}))
    signal_store.register(home, "budget-codex", max_age=900)
    (home / "signals" / "budget-codex.json").write_text(json.dumps(
        {"state": "UNKNOWN", "value": None, "observed_at": now - 7 * 86400,
         "reason": "expired", "rev": 2}))
    (home / "signals" / "budget-codex.seen").touch()
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    line = next(f for f in findings if "budget-codex" in f)
    assert "still admit on a free route with a slot" in line, line
    assert "spontaneous wakes wait" not in line, line


def test_fleet_findings_name_failed_units_and_unassigned(tmp_path):
    now = NOW
    tgft = _fleet_home(tmp_path, "tgft", yields=[now - 60])
    findings = fleet_budget.fleet_findings(
        now, plants={"tgft": str(tgft)},
        runner=_fake_systemctl("tgft-producer-x.service loaded failed failed\n"
                               "plant-tgft-revive.service loaded failed failed\n"
                               "plant-other-revive.service loaded failed failed\n"
                               "other-thing.service loaded failed failed\n"))
    assert any("tgft: 2 failed" in f and "tgft-producer-x.service" in f
               and "plant-tgft-revive.service" in f for f in findings), findings
    assert any("unassigned" in f and "other-thing.service" in f
               and "plant-other-revive.service" in f for f in findings), findings
    assert fleet_budget.fleet_verdict(findings)[0] == 2


def test_fleet_findings_cap_the_failed_unit_names(tmp_path):
    # 13 failures from one missing tree must not flood the signal line: count first,
    # first names shown, the rest summarised (+k more).
    now = NOW
    tgft = _fleet_home(tmp_path, "tgft", yields=[now - 60])
    units = "".join(f"tgft-producer-{i:02d}.service loaded failed failed\n" for i in range(13))
    findings = fleet_budget.fleet_findings(now, plants={"tgft": str(tgft)}, runner=_fake_systemctl(units))
    line = next(f for f in findings if f.startswith("tgft:"))
    assert "13 failed unit(s)" in line and "(+7 more)" in line, line
    assert "tgft-producer-00.service" in line and "tgft-producer-12.service" not in line, line


def test_fleet_findings_no_yield_in_24h_names_the_last_yield(tmp_path):
    # The empty window alone reads the same for an hour-idle plant and a weeks-dead one.
    now = NOW
    stale = _fleet_home(tmp_path, "stale", yields=[now - 90000])
    findings = fleet_budget.fleet_findings(now, plants={"stale": str(stale)}, runner=_fake_systemctl(""))
    assert any("stale: no yield in 24h; last yield 25.0 h ago" in f for f in findings), findings


def test_fleet_findings_no_yield_ever_says_so(tmp_path):
    # A readable wakes directory with no yield record: the age is unknown, not a number.
    now = NOW
    bare = _fleet_home(tmp_path, "bare")
    (bare / "wakes").mkdir()
    findings = fleet_budget.fleet_findings(now, plants={"bare": str(bare)}, runner=_fake_systemctl(""))
    assert any("bare: no yield in 24h; no yield record ever" in f for f in findings), findings


def test_fleet_findings_unreadable_wakes_and_systemctl_failure_are_unknown(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    # no wakes/ dir -> scandir error -> UNKNOWN finding, never a calm zero
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert findings == []  # has yields
    bare = tmp_path / "bare" / ".mishe-tauftauf"
    bare.mkdir(parents=True)
    findings = fleet_budget.fleet_findings(now, plants={"bare": str(bare)}, runner=_fake_systemctl(""))
    assert any("UNKNOWN" in f for f in findings), findings
    class Bad:
        returncode = 1
        stdout = ""
        stderr = "boom"
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=lambda argv, **kw: Bad())
    assert any("UNKNOWN" in f for f in findings), findings

def test_fleet_findings_name_wake_starts_with_no_yield(tmp_path):
    # A plant can yield inside the window and still lose wakes: a start marker whose own
    # key never got a yield is a wake that never ended (13 today in this plant, 16 in gk).
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    lost = f"wake-steward-{int((now - 7200) * 1e9)}"
    (home / "wakes" / f"{lost}.prompt.md").write_text("")
    abandoned = f"wake-pub-{int((now - 7000) * 1e9)}"
    (home / "wakes" / f"{abandoned}.prompt.md").write_text("")
    (home / "wakes" / f"{abandoned}.prompt.out.jsonl").write_text("{}")
    answered = f"wake-docs-{int((now - 5400) * 1e9)}"
    (home / "wakes" / f"{answered}.work-start.json").write_text("")
    (home / "wakes" / f"{answered}.yield.json").write_text("{}")
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert findings == ["a: 2 wake(s) started in the last 24h with no yield "
                        "(1 abandoned (newest 1.9 h ago), 1 lost (newest 2.0 h ago))"], findings


def test_fleet_findings_split_unanswered_wakes_by_work_record(tmp_path):
    # The one count read the same for a vanished process and for a wake that ended and
    # left its transcript: the work record tells them apart (2026-12-15, this plant).
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    wakes = home / "wakes"

    def wake(role, age, work=None):
        key = f"wake-{role}-{int((now - age) * 1e9)}"
        (wakes / f"{key}.prompt.md").write_text("")
        if work is not None:
            (wakes / f"{key}.work.json").write_text(json.dumps(work))

    wake("pub", 7200)                                        # no work record, no stream: lost
    wake("loner", 7150)                                      # same, with a stream: abandoned
    (wakes / f"wake-loner-{int((now - 7150) * 1e9)}.prompt.out.jsonl").write_text("{}")
    wake("health", 7100, {"cut": {"kind": "none"}, "claimed_result": "verified"})
    wake("witness", 7000, {"cut": {"kind": "first_output"}})  # cut before output
    wake("genome", 6900, {"cut": {"kind": "hard_cap"}})
    wake("senses", 6800, {"cut": {"kind": "hard_cap"}})
    # Settled with no claimed result: the engine failed (rtail's turn.failed burst,
    # 2026-12-15) and the mind never got to yield. Not a clean settle. With no stream,
    # there is no cause to name, so it stays the plain key.
    wake("rerun", 6700, {"cut": {"kind": "none"}, "claimed_result": None})
    # A provider tail names its cause instead of one flat "errored": this one is a 429.
    wake("network", 6650, {"cut": {"kind": "none"}, "claimed_result": None})
    (wakes / f"wake-network-{int((now - 6650) * 1e9)}.prompt.out.jsonl").write_text(
        '{"type":"agent_end","messages":[{"stopReason":"error","errorStatus":429}]}\n')
    # Filled the 1800 s engine bound and settled with no claim (bssh, 2026-12-15: 21 of its 68
    # errored starts ran exactly 1800 s and their streams were mid-work): the bound ended a live
    # run, which a reader tells apart from a provider outage by the key. The stream must also
    # not end on a provider error — seconds alone misread a 429 retry loop (health, 1873 s,
    # agent_end 429 after a failed auto_retry_end) as capped.
    wake("bssh", 6600, {"cut": {"kind": "none"}, "claimed_result": None, "engine_seconds": 1800.0})
    (wakes / f"wake-bssh-{int((now - 6600) * 1e9)}.prompt.out.jsonl").write_text(
        '{"type":"message_end","message":{"stopReason":"toolUse"}}\n')
    wake("health", 6500, {"cut": {"kind": "none"}, "claimed_result": None, "engine_seconds": 1873.0})
    (wakes / f"wake-health-{int((now - 6500) * 1e9)}.prompt.out.jsonl").write_text(
        '{"type":"auto_retry_end","success":false}\n'
        '{"type":"agent_end","messages":[{"stopReason":"error","errorStatus":429}]}\n')
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    # Sorted by count, then key: both 429 tails sort together, ahead of the plain keys.
    assert findings == ["a: 10 wake(s) started in the last 24h with no yield "
                        "(2 cut:hard_cap (newest 1.9 h ago), 2 errored (HTTP 429) (newest 1.8 h ago), "
                        "1 abandoned (newest 2.0 h ago), 1 cut:first_output (newest 1.9 h ago), "
                        "1 errored (newest 1.9 h ago), 1 errored@cap (newest 1.8 h ago), "
                        "1 lost (newest 2.0 h ago), 1 settled (newest 2.0 h ago))"], findings


def test_fleet_findings_name_the_containment_trip_that_killed_a_wake(tmp_path):
    # Measured 2026-12-18: 35 of 39 stream-without-work-record wakes in 24 h ended within
    # 41 s of a containment trip (the guard SIGKILLs the slice), so the split names the
    # trip instead of a bare "abandoned"; a wake far from any trip keeps the plain class.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    wakes = home / "wakes"
    killed = f"wake-pub-{int((now - 7200) * 1e9)}"
    (wakes / f"{killed}.prompt.md").write_text("")
    stream = wakes / f"{killed}.prompt.out.jsonl"
    stream.write_text('{"type":"tool_execution_start"}\n')
    ended = now - 480
    os.utime(stream, (ended, ended))
    loner = f"wake-docs-{int((now - 7000) * 1e9)}"
    (wakes / f"{loner}.prompt.md").write_text("")
    other = wakes / f"{loner}.prompt.out.jsonl"
    other.write_text("{}")
    os.utime(other, (now - 900, now - 900))
    trips = [(ended + 2, "host filesystem probe unavailable"),
             # Before the wake started: an old trip must never name this wake's cause.
             (now - 7200, "explicit stop")]
    counts, error = fleet_budget._unanswered_starts(home, now, trips=trips)
    assert error is None, error
    assert counts == {"killed (host filesystem probe unavailable)": 1, "abandoned": 1}, counts
    assert fleet_budget._unanswered_starts(home, now, trips=[])[0] == {"abandoned": 2}


def test_unanswered_starts_reads_the_containment_state_once_per_scan(tmp_path, monkeypatch):
    # The state dir holds 24926 entries: one glob per unanswered wake cost 4.6 s of a 20 s
    # producer run over this plant (2026-12-22). A scan reads it once, whatever its start count.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    for started in (7200, 7000, 6800):
        key = f"wake-pub-{int((now - started) * 1e9)}"
        (home / "wakes" / f"{key}.prompt.md").write_text("")
        (home / "wakes" / f"{key}.prompt.out.jsonl").write_text("{}")
    reads = []
    monkeypatch.setattr(fleet_budget, "_containment_trips",
                        lambda state=None: reads.append(state) or [(now - 500, "host filesystem probe unavailable")])
    counts, error = fleet_budget._unanswered_starts(home, now)
    assert error is None, error
    assert counts == {"abandoned": 3}, counts
    assert len(reads) == 1, reads


def test_fleet_findings_do_not_count_a_start_inside_the_grace(tmp_path):
    # The engine hard cap is 35 min: a wake started a minute ago has not failed yet.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    (home / "wakes" / f"wake-pub-{int((now - 120) * 1e9)}.prompt.md").write_text("")
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert findings == [], findings



def test_fleet_findings_stale_pin_record_is_named(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "p", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": "aaaaaaaaaaaa0000"}))
    target = tmp_path / "bbbbbbbbbbbb1111"
    target.mkdir()
    (home / "runtime" / "current").symlink_to(target)
    findings = fleet_budget.fleet_findings(now, plants={"p": str(home)}, runner=_fake_systemctl(""))
    assert any("pin record stale" in f for f in findings), findings


def test_fleet_findings_dangling_pin_is_named_over_a_matching_record(tmp_path):
    # realpath names the deleted release's sha, so pointer and record agree while the
    # plant runs nothing: the missing target is the finding, not agreement.
    now = NOW
    home = _fleet_home(tmp_path, "p", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": "cccccccccccc2222"}))
    (home / "runtime" / "current").symlink_to(tmp_path / "gone" / "cccccccccccc2222")
    findings = fleet_budget.fleet_findings(now, plants={"p": str(home)}, runner=_fake_systemctl(""))
    assert any("pin target missing (pointer ccccccccc)" in f for f in findings), findings


def test_fleet_findings_name_a_pin_stale_beyond_the_red_age(tmp_path):
    # 2026-12-16: gk/bssh/rtail ran a 2026-11-26 pin, 3112 commits behind HEAD, while the
    # pin leg judged only pointer/record agreement. Age past pin-lag's red_age is a finding.
    now = NOW
    home = _fleet_home(tmp_path, "gk", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    pin = "b5b75a3eae833e0f6f794af16167f8f5811a606e"
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": pin}))
    target = tmp_path / "gk" / ".mishe-tauftauf" / "releases" / pin
    target.mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(target)
    head = "e9eabfc399a87b5152df3d533460904975cf905b"
    times = [int(now - 20 * 86400), int(now - 19 * 86400)]
    runner = _git_or_fake(_fake_systemctl(""), head, times)
    findings = fleet_budget.fleet_findings(now, plants={"gk": str(home)}, runner=runner)
    assert any("gk: pin stale" in f and "2 commit(s) behind HEAD" in f for f in findings), findings


def test_fleet_findings_pin_within_the_red_age_is_not_named(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "gk", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    pin = "b5b75a3eae833e0f6f794af16167f8f5811a606e"
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": pin}))
    target = tmp_path / "gk" / ".mishe-tauftauf" / "releases" / pin
    target.mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(target)
    head = "e9eabfc399a87b5152df3d533460904975cf905b"
    runner = _git_or_fake(_fake_systemctl(""), head, [int(now - 3600)])
    findings = fleet_budget.fleet_findings(now, plants={"gk": str(home)}, runner=runner)
    assert not any("pin stale" in f for f in findings), findings


def test_fleet_findings_name_a_stale_pin_whose_plant_has_no_promoter(tmp_path):
    # 2026-12-19: gbt/rtail/tgft pins froze 2026-12-16 when their cadence units went away,
    # and every fleet tick named them "pin stale" like a stalled promoter. A plant with no
    # promotion unit in its prefix says so, so a resolver knows no timer there can move it.
    now = NOW
    home = _fleet_home(tmp_path, "gbt", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    pin = "b5b75a3eae833e0f6f794af16167f8f5811a606e"
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": pin}))
    target = tmp_path / "gbt" / ".mishe-tauftauf" / "releases" / pin
    target.mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(target)
    head = "e9eabfc399a87b5152df3d533460904975cf905b"
    units = tmp_path / "units"
    units.mkdir()
    # gbt's own release producer publishes a GitHub release; it never promotes a pin.
    (units / "gbt-producer-release.timer").write_text("")
    runner = _git_or_fake(_fake_systemctl(""), head, [int(now - 20 * 86400)])
    findings = fleet_budget.fleet_findings(now, plants={"gbt": str(home)}, runner=runner,
                                          unit_dir=str(units))
    row = next(f for f in findings if "gbt: pin stale" in f)
    assert "no promotion unit installed for gbt" in row, findings
    assert "cannot move" in row, findings
    # The same stale pin with a cadence installed is the plain stall finding.
    (units / "gbt-producer-delivery-cadence.timer").write_text("")
    findings = fleet_budget.fleet_findings(now, plants={"gbt": str(home)}, runner=runner,
                                          unit_dir=str(units))
    row = next(f for f in findings if "gbt: pin stale" in f)
    assert "no promotion unit" not in row, findings
    assert "cannot move" not in row, findings


def test_fleet_findings_pin_age_reads_one_log_entry_per_line(tmp_path):
    # a real `git log --format=%ct` body puts one time per line; the read must not
    # collapse lines into one token, and the sha's trailing newline must not hide it
    now = NOW
    home = _fleet_home(tmp_path, "gk", yields=[now - 60])
    (home / "health").mkdir()
    (home / "runtime").mkdir()
    pin = "b5b75a3eae833e0f6f794af16167f8f5811a606e"
    (home / "health" / "runtime-release.json").write_text(json.dumps({"sha": pin}))
    target = tmp_path / "gk" / ".mishe-tauftauf" / "releases" / pin
    target.mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(target)
    head = "e9eabfc399a87b5152df3d533460904975cf905b"
    times = [int(now - 5 * 3600), int(now - 4 * 3600)]
    findings = fleet_budget.fleet_findings(now, plants={"gk": str(home)},
                                          runner=_git_or_fake(_fake_systemctl(""), head, times))
    assert any("gk: pin stale" in f and "2 commit(s) behind HEAD" in f for f in findings), findings

def test_fleet_findings_name_a_probe_skipped_by_its_condition(tmp_path):
    # 2026-12-14: rtail's and nginx2root's probes were dead since 2026-12-13, skipped by the
    # containment condition, so no root-fs sample was written while the fleet legs stayed calm.
    now = NOW
    rtail = _fleet_home(tmp_path, "rtail", yields=[now - 60])
    _probe_sample(rtail, now - 65000)
    findings = fleet_budget.fleet_findings(
        now, plants={"rtail": str(rtail)},
        runner=_fake_systemctl("", probes={"rtail-dual-probe.service": ("inactive", "no")}))
    line = next(f for f in findings if "root-fs probe" in f)
    assert "rtail-dual-probe.service inactive" in line and "skipped by its condition" in line, line
    assert fleet_budget.fleet_verdict(findings)[0] == 2


def test_fleet_findings_name_a_probe_that_was_never_installed(tmp_path):
    # systemd reports ConditionResult=no for a unit it does not know, so an absent probe must
    # not read as "skipped by its condition": the fix is an install, not a restart.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl("", probes={}))
    line = next(f for f in findings if "root-fs probe" in f)
    assert "a-dual-probe.service not installed" in line and "skipped" not in line, line


def test_fleet_findings_name_an_active_probe_with_stale_samples(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    _probe_sample(home, now - fleet_budget.PROBE_STALE_S - 1)
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)},
        runner=_fake_systemctl("", probes={"a-dual-probe.service": ("active", "yes")}))
    assert any("root-fs probe sample" in f and "old" in f for f in findings), findings


def test_fleet_findings_probe_leg_is_quiet_when_the_probe_is_live(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    _probe_sample(home, now - 2)
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)},
        runner=_fake_systemctl("", probes={"a-dual-probe.service": ("active", "yes")}))
    assert findings == []


def test_fleet_findings_unreadable_probe_state_is_unknown_not_calm(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    _probe_sample(home, now - 2)
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    assert not any("root-fs probe" in f for f in findings), findings
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)},
        runner=lambda argv, **kw: _R("", returncode=1) if "show" in argv else _R(""))
    assert any("UNKNOWN" in f and "probe" in f for f in findings), findings


def test_fleet_findings_name_a_parked_plant_as_parked_not_silent(tmp_path):
    # nginx2root has had every wake path disabled since 2026-11-20: its silence is a decision,
    # and "no yield in 24h; last yield 24.7 d ago" read the same as a stalled plant.
    now = NOW
    parked = _fleet_home(tmp_path, "nginx2root", yields=[now - 25 * 86400])
    table = ("nginx2root-wake-nginxsec.path disabled enabled\n"
             "nginx2root-wake-operator.path disabled enabled\n"
             "nginx2root-wake-witness.path  disabled enabled\n"
             "nginx2root-arm.service        enabled  enabled\n")
    findings = fleet_budget.fleet_findings(
        now, plants={"nginx2root": str(parked)}, runner=_fake_systemctl("", unit_files=table))
    assert findings == ["nginx2root: parked (3 wake path(s) disabled; last yield 25.0 d ago)"], findings


def test_fleet_findings_partially_disabled_paths_are_not_parked(tmp_path):
    # One enabled wake path still takes triggers: the plant works and is judged by its yields.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 90000])
    table = ("a-wake-docs.path     disabled enabled\n"
             "a-wake-genome.path   enabled  enabled\n")
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)}, runner=_fake_systemctl("", unit_files=table))
    assert any("no yield in 24h" in f and "parked" not in f for f in findings), findings


def test_fleet_findings_unreadable_unit_files_is_unknown_not_calm(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)},
        runner=lambda argv, **kw: _R("", returncode=1) if "list-unit-files" in argv else _R(""))
    assert any("UNKNOWN" in f and "wake path state" in f for f in findings), findings


def test_fleet_verdict_empty_registry_is_unknown_not_green():
    assert fleet_budget.fleet_verdict([], plants_seen=0)[0] == 3


def test_fleet_findings_name_a_dead_revive_timer(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)},
        runner=_fake_systemctl("", revives={"plant-a-revive.timer": ("inactive", "yes")}))
    assert findings == ["a: self-revival timer inactive"], findings
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)}, runner=_fake_systemctl("", revives={}))
    assert findings == ["a: self-revival timer not installed"], findings


def test_fleet_findings_parked_plant_needs_no_revive_timer(tmp_path):
    # nginx2root by design: parked plants run no revive timer and must not redden for it.
    now = NOW
    parked = _fleet_home(tmp_path, "nginx2root", yields=[now - 25 * 86400])
    table = "nginx2root-wake-nginxsec.path disabled enabled\n"
    findings = fleet_budget.fleet_findings(
        now, plants={"nginx2root": str(parked)},
        runner=_fake_systemctl("", unit_files=table, revives={}))
    assert findings == ["nginx2root: parked (1 wake path(s) disabled; last yield 25.0 d ago)"], findings


def test_fleet_findings_name_a_missing_or_stale_budget_mirror(tmp_path):
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    kw = dict(runner=_fake_systemctl(""), mirror_signals=("budget-free",), mirror_plants=("a",))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, **kw)
    assert any("budget mirror 'budget-free' not registered" in f for f in findings), findings
    # A plant outside the mirror list is judged on yields, not on mirrors it must not get.
    findings = fleet_budget.fleet_findings(
        now, plants={"a": str(home)}, runner=_fake_systemctl(""), mirror_signals=("budget-free",))
    assert findings == [], findings
    sig = home / "signals"
    sig.mkdir(exist_ok=True)
    (sig / "registry.json").write_text(json.dumps({"budget-free": {"max_age": 900.0}}))
    (sig / "budget-free.json").write_text(json.dumps(
        {"value": "GREEN", "state": "OK", "observed_at": now - 7200, "source": "fleet-budget", "rev": 1}))
    seen = sig / "budget-free.seen"
    seen.touch()
    os.utime(seen, (now - 7200, now - 7200))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, **kw)
    assert any("budget mirror 'budget-free' stale" in f for f in findings), findings
    # An unchanged value keeps its old edge observed_at: the mirror producer is alive while
    # .seen is fresh, and that must not be named stale (2026-12-16 gk/tgft mirrors).
    (sig / "budget-free.json").write_text(json.dumps(
        {"value": "GREEN", "state": "OK", "observed_at": now - 7200, "source": "fleet-budget", "rev": 2}))
    os.utime(seen, (now - 60, now - 60))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, **kw)
    assert findings == [], findings
    (sig / "budget-free.json").write_text(json.dumps(
        {"value": "GREEN", "state": "OK", "observed_at": now - 60, "source": "fleet-budget", "rev": 3}))
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, **kw)
    assert findings == [], findings


def test_fleet_findings_name_codex_usage_limit_on_no_yield_wake(tmp_path):
    # rtail, 2026-12-19: 76 started wakes in 24 h ended on codex's turn.failed usage-limit
    # text; the no-yield split called each bare "errored" instead of naming the cause.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    key = f"wake-operator-{int((now - 7000) * 1e9)}"
    (home / "wakes" / f"{key}.prompt.md").write_text("")
    (home / "wakes" / f"{key}.work.json").write_text(json.dumps(
        {"cut": {"kind": "none"}, "claimed_result": None}))
    (home / "wakes" / f"{key}.prompt.out.jsonl").write_text("\n".join([
        '{"type":"thread.started","thread_id":"t"}',
        '{"type":"error","message":"You\'ve hit your usage limit. Try again at Jan 17th, 2027 3:08 PM."}',
        '{"type":"turn.failed","error":{"message":"You\'ve hit your usage limit. Try again at Jan 17th, 2027 3:08 PM."}}',
    ]) + "\n")
    counts, error = fleet_budget._unanswered_starts(home, now)
    assert error is None, error
    assert counts == {"errored (You've hit your usage limit. Try again at Jan 17th, 2027 3:0)": 1}, counts


def test_fleet_findings_name_claude_refusal_on_no_yield_wake(tmp_path):
    # This plant, 2026-12-23: 9 of 11 unlabelled errored starts ran the Claude CLI and were
    # refused a spent weekly window. Their only output is the result document, so the split
    # called each a flat "errored" (and a document-only start with no work record "lost").
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    refused = json.dumps({"is_error": True, "api_error_status": 429,
                          "api_error": "usage_limit_reached",
                          "result": "You've hit your weekly limit · resets 3am (UTC)"})
    wakes = home / "wakes"
    key = f"wake-docs-{int((now - 7000) * 1e9)}"
    (wakes / f"{key}.prompt.md").write_text("")
    (wakes / f"{key}.work.json").write_text(json.dumps(
        {"cut": {"kind": "none"}, "claimed_result": None}))
    (wakes / f"{key}.prompt.out.json").write_text(refused)
    counts, error = fleet_budget._unanswered_starts(home, now)
    assert error is None, error
    assert counts == {"errored (HTTP 429)": 1}, counts
    # No work record, only the document: the engine ran, so it is not a vanished process.
    bare = f"wake-pub-{int((now - 6900) * 1e9)}"
    (wakes / f"{bare}.prompt.md").write_text("")
    (wakes / f"{bare}.prompt.out.json").write_text(refused)
    counts, error = fleet_budget._unanswered_starts(home, now)
    assert error is None, error
    assert counts == {"errored (HTTP 429)": 1, "abandoned": 1}, counts


def test_fleet_findings_name_withdrawn_model_on_no_yield_wake(tmp_path):
    # 2026-12-24: opencode-go withdrew subq-savant-1.4-free; bssh and tgft lost every wake
    # (246 and 246 in 24 h) as omp exited with 'Model "..." not found' and no events. The
    # split reported all of them as flat "errored"; it now names the missing model.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    wakes = home / "wakes"
    key = f"wake-docs-{int((now - 7000) * 1e9)}"
    (wakes / f"{key}.prompt.md").write_text("")
    (wakes / f"{key}.work.json").write_text(json.dumps(
        {"cut": {"kind": "none"}, "claimed_result": None}))
    (wakes / f"{key}.prompt.out.jsonl").write_text(
        'Model "opencode-go/subq-savant-1.4-free" not found\n'
        'Run `omp models find <pattern>` to search\n'
        ' or `omp models` to list all.\n')
    counts, error = fleet_budget._unanswered_starts(home, now)
    assert error is None, error
    assert counts == {"errored (model opencode-go/subq-savant-1.4-free not found)": 1}, counts


def test_fleet_findings_name_paid_role_gated_by_registered_budget_free(tmp_path):
    # 2027-01-01: gbt's four paid opencode-go roles and gk's oracle/porter name budget-free.
    # That gate reads GREEN because free opencode-go models still yield, while the paid Go
    # allowance is spent (GoUsageLimitError, resets in ~14d). Their wakes admit and die after
    # ~12 min each. A paid model must be gated by its provider's budget signal.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    for role in ("oracle", "porter"):
        (engines / f"{role}.json").write_text(json.dumps(
            {"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash", "budget_signal": "budget-free"}))
    (engines / "novice.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/beam-contributor",
         "budget_signal": "budget-free"}))
    # beam-contributor has no "free" in its name; the budget view's free_models marks it free.
    (home / "engine").mkdir(exist_ok=True)
    (home / "engine" / "budget.json").write_text(json.dumps({
        "free_models": {"omp:opencode-go/beam-contributor:-": {"free": True}}}))
    signal_store.register(home, "budget-free", max_age=900)
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    line = next(f for f in findings if "budget-free" in f and "paid role" in f)
    assert "'oracle'" in line and "'porter'" in line, line
    assert "free-route gate" in line and "fail provider-side" in line, line
    assert not any("'novice'" in f for f in findings), findings


def test_fleet_findings_name_free_role_gated_by_registered_paid_signal(tmp_path):
    # A free model never draws a paid account's window, so waiting on its budget signal holds
    # the role when that account is spent while the free route could work.
    now = NOW
    home = _fleet_home(tmp_path, "a", yields=[now - 60])
    engines = home / "engines"
    engines.mkdir()
    (engines / "novice.json").write_text(json.dumps(
        {"engine": "omp", "model": "opencode-go/iceman-contributor-free",
         "budget_signal": "budget-codex"}))
    signal_store.register(home, "budget-codex", max_age=900)
    findings = fleet_budget.fleet_findings(now, plants={"a": str(home)}, runner=_fake_systemctl(""))
    line = next(f for f in findings if "budget-codex" in f and "free-model role" in f)
    assert "'novice'" in line and "paid-account gate" in line, line


def test_usage_text_names_the_largest_burner_first():
    wake = {"by_plant": {"gk": {"tokens": 81285, "wakes": 5}, "mishe": {"tokens": 9761928, "wakes": 10},
                         "gbt": {"tokens": 0, "wakes": 8}}}
    assert fleet_budget.usage_text(wake) == (
        "usage 1h: mishe 9761928 tok/10 wakes, gk 81285 tok/5 wakes, gbt 0 tok/8 wakes")


def test_usage_text_empty_when_no_plant_has_wakes():
    assert fleet_budget.usage_text({"by_plant": {}}) == ""
    assert fleet_budget.usage_text({}) == ""


def test_fleet_verdict_appends_usage_to_green_and_red_but_not_unknown():
    line = "usage 1h: a 1 tok/1 wakes"
    assert fleet_budget.fleet_verdict([], usage=line) == (
        0, "fleet green: every plant has failed units 0 and a yield in 24h; " + line)
    assert fleet_budget.fleet_verdict(["x: finding"], usage=line) == (2, "x: finding; " + line)
    assert fleet_budget.fleet_verdict([], plants_seen=0, usage=line)[0] == 3
    assert "usage" not in fleet_budget.fleet_verdict([], plants_seen=0, usage=line)[1]


def test_monthly_cap_429_is_named_apart_from_a_rate_limit(tmp_path):
    # gk 2026-01-02: an OpenCode Go monthly cap arrived as HTTP 429 with "(monthly, resets in
    # 14d 7h)". It must not read as the same transient 429 as a rate limit.
    wakes = tmp_path / "wakes"
    wakes.mkdir()
    (wakes / "wake-monthly-1.prompt.out.jsonl").write_text(
        '{"type":"agent_end","messages":[{"stopReason":"error","errorStatus":429,'
        '"errorMessage":"429 OpenCode Go usage limit reached (monthly, resets in 14d 7h)"}]}\n')
    (wakes / "wake-rate-1.prompt.out.jsonl").write_text(
        '{"type":"agent_end","messages":[{"stopReason":"error","errorStatus":429}]}\n')
    assert fleet_budget._stream_provider_label(tmp_path, "wake-monthly-1") == "HTTP 429 monthly cap"
    assert fleet_budget._stream_provider_label(tmp_path, "wake-rate-1") == "HTTP 429"

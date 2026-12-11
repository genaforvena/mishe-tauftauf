"""The shared budget view reaches listed siblings, fails closed, and writes nothing else."""
import json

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


def test_derived_free_is_published_locally_too(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path, cooling_active=True)
    fleet_budget.publish(repo, main, units, now=NOW)
    assert signal_store.read(main, "budget-free", now=NOW).value == "RED"
    assert signal_store.read(sib, "budget-free", now=NOW).value == "RED"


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


def test_unknown_source_signal_mirrors_as_unknown_not_green(tmp_path):
    repo, main, units, sib, _ = _world(tmp_path)
    signal_store.observe_unknown(main, "budget-claude", now=NOW - 1, source="t", reason="no collector")
    fleet_budget.publish(repo, main, units, now=NOW)
    sig = signal_store.read(sib, "budget-claude", now=NOW)
    assert sig.value is None and sig.state != signal_store.OK


def test_verdict_codes():
    assert fleet_budget.verdict({"a": "ok"})[0] == 0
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

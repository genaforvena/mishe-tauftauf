"""The next-due churn detector pairs every timer start with the due handler run it was meant to cause."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_check():
    spec = importlib.util.spec_from_file_location("next_due_churn", ROOT / "checks" / "next-due-churn.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HOME = "/site/us"


def _base():
    return load_check().timer_base(HOME)


def test_a_kept_timer_that_fires_is_not_churn():
    check = load_check()
    base = _base()
    journal = "\n".join([
        f"Started {base}-aaaa11111111.timer - python --home {HOME} due.",
        f"Starting {base}-aaaa11111111.service - python --home {HOME} due...",
        f"Finished {base}-aaaa11111111.service - python --home {HOME} due.",
    ])
    timers, services = check.units_started(journal, home=HOME)
    assert timers == {"aaaa11111111"}
    assert check.evaluate(timers, services, window_s=600, home=HOME)[0] == 0


def test_replacements_without_a_fire_are_red():
    # Measured shape at release 4f0962ae: a start every few seconds, one due handler run.
    check = load_check()
    base = _base()
    names = [f"{i:012x}" for i in range(1, 16)]
    journal = "\n".join(
        [f"Started {base}-{name}.timer - python --home {HOME} due." for name in names]
        + [f"Finished {base}-000000000001.service - python --home {HOME} due."])
    timers, services = check.units_started(journal, home=HOME)
    code, lines = check.evaluate(timers, services, window_s=600, home=HOME)
    assert code == 2, lines
    assert "14 replaced without a run" in lines[0]


def test_the_threshold_decides_between_kept_and_replaced():
    check = load_check()
    timers = {f"{i:012x}" for i in range(1, 12)}  # 11 starts
    services = {f"{i:012x}" for i in range(1, 2)}  # one fired, 10 replaced
    assert check.evaluate(timers, services, window_s=600, home=HOME, max_churn=10)[0] == 0
    assert check.evaluate(timers, services, window_s=600, home=HOME, max_churn=9)[0] == 2


def test_an_empty_window_is_undecidable_not_green():
    check = load_check()
    code, lines = check.evaluate(set(), set(), window_s=600, home=HOME)
    assert code == 3
    assert "next-due-armed.py owns" in lines[0]


def test_service_lines_only_match_this_unit_family():
    check = load_check()
    timers, services = check.units_started(
        f"Started {_base()}-aaaa11111111.timer - python --home {HOME} due.\n"
        "Started mishe-producer-next-due-armed.service - Mishe producer next-due-armed.\n",
        home=HOME)
    assert timers == {"aaaa11111111"}
    assert services == set()

def test_a_neighbour_plants_timer_is_not_our_churn():
    check = load_check()
    base, theirs = _base(), check.timer_base("/site/them")
    journal = "\n".join([
        f"Started {base}-aaaa11111111.timer - python -m mishe_tauftauf --home /site/us due.",
        f"Started {theirs}-bbbb22222222.timer - python -m mishe_tauftauf --home /site/them due.",
    ])
    timers, services = check.units_started(journal, home="/site/us")
    assert timers == {"aaaa11111111"}
    assert check.evaluate(timers, services, window_s=600, home=HOME)[0] == 0
def test_a_home_path_that_extends_ours_is_not_our_churn():
    check = load_check()
    base = _base()
    journal = "\n".join([
        f"Started {base}-aaaa11111111.timer - python --home /site/us due.",
        f"Started {base}-bbbb22222222.timer - python --home /site/us-b due.",
    ])
    timers, services = check.units_started(journal, home="/site/us")
    assert timers == {"aaaa11111111"}


def test_plant_tagged_timer_names_are_paired_by_arm_hex():
    check = load_check()
    base = _base()
    journal = "\n".join([
        f"Started {base}-aaaa11111111.timer - python --home /site/us due.",
        f"Finished {base}-aaaa11111111.service - python --home /site/us due.",
    ])
    timers, services = check.units_started(journal, home="/site/us")
    assert timers == services == {"aaaa11111111"}
    assert check.evaluate(timers, services, window_s=600, home=HOME)[0] == 0


def test_each_plant_matches_only_its_own_prefix():
    # finest-tunes is plant tgft (plant.json prefix), so its timers are tgft-next-due-*.
    check = load_check()
    ours, theirs = check.timer_base(HOME), check.timer_base("/site/them")
    assert ours.startswith("mishe-next-due-") and theirs.startswith("mishe-next-due-")
    journal = (f"Started {ours}-aaaa11111111.timer - python --home /site/us due.\n"
               f"Started {theirs}-bbbb22222222.timer - python --home /site/them due.")
    timers, _ = check.units_started(journal, home="/site/us")
    assert timers == {"aaaa11111111"}


def test_a_bare_run_is_unknown_not_a_cross_plant_red(monkeypatch):
    check = load_check()
    monkeypatch.setattr(check, "read_journal", lambda _w:
                        f"Started {check.timer_base('/site/them')}-aaaa11111111.timer "
                        "- python --home /site/them due.")
    assert check.main([]) == 3

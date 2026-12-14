import threading
import time

import pytest

from mishe_tauftauf import plant_lock as pl


def unit(unit_dir, prefix, home):
    (unit_dir / f"{prefix}-arm.service").write_text(f"[Service]\nEnvironment=MISHE_SEED_HOME={home}\n")


@pytest.fixture
def world(tmp_path):
    units = tmp_path / "units"
    units.mkdir()
    a, b = tmp_path / "a" / "site", tmp_path / "b" / "site"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    return units, a.resolve(), b.resolve()


def sync(units, home, prefix, **kw):
    with pl.guard(home, prefix, units, live=True, bind=True, **kw):
        pass


def test_default_prefix_against_another_plants_site_is_refused(world):
    units, a, b = world
    unit(units, "mishe", a)
    with pytest.raises(pl.PlantLockError, match="units for"):
        sync(units, b, "mishe")                      # the 2026-12-09 case
    assert not (b / "plant.json").exists() and pl.registry(units) == {}


def test_bound_prefix_refuses_a_different_site_and_a_site_refuses_a_different_prefix(world):
    units, a, b = world
    unit(units, "pa", a)
    sync(units, a, "pa")
    assert pl.registry(units)["pa"]["home"] == str(a) and pl.site_prefix(a) == "pa"
    with pytest.raises(pl.PlantLockError, match="belongs to the site"):
        sync(units, b, "pa")
    with pytest.raises(pl.PlantLockError, match="belongs to prefix"):
        sync(units, a, "mishe")
    sync(units, a, "pa")                             # the owner is always fine


def test_new_plant_needs_an_explicit_claim_and_rebind_is_explicit(world):
    units, a, b = world
    with pytest.raises(pl.PlantLockError, match="--claim-prefix"):
        sync(units, a, "fresh")
    sync(units, a, "fresh", claim=True)
    sync(units, a, "fresh")
    sync(units, b, "fresh", rebind=True)
    assert pl.registry(units)["fresh"]["home"] == str(b)


def test_doctor_and_scratch_dirs_write_nothing(world, tmp_path):
    units, a, b = world
    unit(units, "pa", a)
    with pl.guard(a, "pa", units, live=True, bind=False):
        pass
    assert pl.registry(units) == {} and not (a / "plant.json").exists()
    scratch = tmp_path / "probe"
    with pl.guard(b, "anything", scratch, live=False, bind=True):
        pass                                          # unbound site, scratch dir: allowed
    assert not scratch.exists()


def test_syncs_do_not_interleave(world):
    units, a, _ = world
    unit(units, "pa", a)
    order = []

    def slow():
        with pl.guard(a, "pa", units, live=True, bind=True):
            order.append("slow-in")
            time.sleep(0.4)
            order.append("slow-out")

    t = threading.Thread(target=slow)
    t.start()
    time.sleep(0.1)
    with pl.guard(a, "pa", units, live=True, bind=True):
        order.append("fast")
    t.join()
    assert order == ["slow-in", "slow-out", "fast"]


def test_doctors_share_the_lock_but_a_sync_excludes_them(world):
    """Two read-only callers hold the lock at once; a sync waits for them.

    Doctor used to take the exclusive lock for its whole run, so one doctor
    waiting behind another (or behind a sync) could be killed at its unit's
    start limit (2026-12-14 03:39Z, 300 s, no phase output to show where).
    """
    units, a, _ = world
    unit(units, "pa", a)
    inside = threading.Event()
    release = threading.Event()

    def slow_doctor():
        with pl.guard(a, "pa", units, live=True, bind=False):
            inside.set()
            release.wait(5)

    t = threading.Thread(target=slow_doctor)
    t.start()
    assert inside.wait(5)
    with pl.guard(a, "pa", units, live=True, bind=False):
        pass                                          # a second reader proceeds while the first holds it
    state = {"entered": False}

    def sync():
        with pl.guard(a, "pa", units, live=True, bind=True):
            state["entered"] = True

    w = threading.Thread(target=sync)
    w.start()
    time.sleep(0.2)
    assert not state["entered"]                    # the writer waits for the reader
    release.set()
    t.join()
    w.join()
    assert state["entered"]


def test_adopt_binds_consistent_plants_and_problems_report_clobbering(world):
    units, a, b = world
    unit(units, "pa", a)
    unit(units, "pb", b)
    assert sorted(pl.adopt(units)) == [f"pa -> {a}", f"pb -> {b}"]
    assert pl.problems(units) == []
    unit(units, "pb", a)                              # pb's units rewritten to point at a's site
    assert "plant pb" in pl.problems(units)[0]

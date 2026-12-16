import pytest

from mishe_tauftauf import slice_memory_reclaim as smr

HIGH = 16 * 1024 ** 3


def _slice(root, *, current, high=str(HIGH), psi="some avg10=0.00 avg60=0.10 total=100\nfull avg10=0.00 avg60=0.00 total=0\n",
           events="low 0\nhigh 3882784\nmax 10018\noom_kill 37\n"):
    base = root / smr.SLICE
    base.mkdir(parents=True, exist_ok=True)
    (base / "memory.current").write_text(f"{current}\n")
    (base / "memory.high").write_text(f"{high}\n")
    (base / "memory.pressure").write_text(psi)
    (base / "memory.events").write_text(events)
    return base


def test_below_trigger_writes_nothing(tmp_path):
    base = _slice(tmp_path, current=int(0.80 * HIGH))
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and record["amount"] == 0
    assert not (base / "memory.reclaim").exists()


def test_above_trigger_calm_psi_writes_capped_amount(tmp_path):
    base = _slice(tmp_path, current=int(0.95 * HIGH))
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is True
    assert record["amount"] == smr.MAX_RECLAIM_BYTES
    assert (base / "memory.reclaim").read_text().strip() == str(smr.MAX_RECLAIM_BYTES)


def test_amount_never_reclaims_below_half_of_high(tmp_path):
    # Small high so the floor binds: current 900, high 1000 -> amount 400, not the 2 GiB cap.
    _slice(tmp_path, current=900, high="1000")
    record = smr.run_reclaim(tmp_path, write=False)
    assert record["amount"] == 400
    assert record["write"] is False
def test_hot_psi_blocks_even_above_trigger(tmp_path):
    base = _slice(tmp_path, current=int(0.95 * HIGH),
                  psi="some avg10=1.50 avg60=0.10 total=100\nfull avg10=0.00 avg60=0.00 total=0\n")
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and "not calm" in record["reason"]
    assert not (base / "memory.reclaim").exists()


@pytest.mark.parametrize("psi,marker", [
    ("", "pressure"),
    ("full avg10=0.00 avg60=0.00 total=0\n", "pressure"),
])
def test_unreadable_psi_blocks(tmp_path, psi, marker):
    _slice(tmp_path, current=int(0.95 * HIGH), psi=psi)
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and marker in record["reason"]


def test_unbounded_or_unreadable_high_blocks(tmp_path):
    _slice(tmp_path, current=int(0.95 * HIGH), high="max")
    record = smr.run_reclaim(tmp_path)
    assert record["write"] is False and "unreadable" in record["reason"]


def test_dry_run_writes_nothing(tmp_path):
    base = _slice(tmp_path, current=int(0.95 * HIGH))
    record = smr.run_reclaim(tmp_path, write=False)
    assert record["write"] is False and record["amount"] == smr.MAX_RECLAIM_BYTES
    assert "would reclaim" in record["reason"]
    assert not (base / "memory.reclaim").exists()


def test_decision_unknown_inputs_block():
    assert smr.reclaim_decision(None, HIGH, 0.0, 0.0)[0] is False
    assert smr.reclaim_decision(HIGH, HIGH, None, 0.0)[0] is False
    assert smr.reclaim_decision(HIGH, HIGH, 0.0, None)[0] is False

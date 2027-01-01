"""A free start-ledger lock must not name a holder that has exited.

The holder record is written while the flock is held, so a timeout can say who held it. It was
never cleared on release: the bssh ledger still said ``pid=2896899 since=10:35Z`` long after that
process died. Clearing it on release keeps a timeout message from blaming a dead writer.
"""
from __future__ import annotations

from pathlib import Path

from mishe_tauftauf import wake


def test_release_clears_holder_text(tmp_path: Path) -> None:
    wake._ledger_update(tmp_path, lambda ledger: ledger.update(x=1))
    lock = tmp_path / (wake.START_LEDGER.rsplit(".", 1)[0] + ".lock")
    assert lock.read_text() == ""


def test_held_lock_still_names_holder(tmp_path: Path) -> None:
    import fcntl

    lock = tmp_path / (wake.START_LEDGER.rsplit(".", 1)[0] + ".lock")
    lock.write_text("pid=1 since=2027-01-01T00:00:00Z argv=other\n")
    with open(lock, "a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        assert "pid=1" in wake._lock_holder(held)
        fcntl.flock(held.fileno(), fcntl.LOCK_UN)

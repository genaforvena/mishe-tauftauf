"""checks/linked-sites.py: a peer that does not reciprocate is RED, never GREEN.

The 2026-12-14 failure this pins: a cross-plant DM to finest-tunes was lost
because the target registry had no entry for the sending site.
``_require_linked_site`` refuses it at the target CLI, so the gap is only
visible if someone checks reciprocity before sending.
"""
import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("linked_sites", REPO / "checks/linked-sites.py")
linked = importlib.util.module_from_spec(spec)
spec.loader.exec_module(linked)


def write_registry(home: Path, homes: list[str]) -> None:
    health = home / "health"
    health.mkdir(parents=True, exist_ok=True)
    (health / "linked-sites.json").write_text(
        json.dumps({"version": 1, "sites": [{"session": f"peer-{i}", "home": h}
                                            for i, h in enumerate(homes)]}),
        encoding="utf-8")


def test_reciprocal_peers_are_green(tmp_path):
    own, peer = tmp_path / "own", tmp_path / "peer"
    write_registry(own, [str(peer)])
    write_registry(peer, [str(own)])
    code, message = linked.check(own)
    assert code == linked.GREEN
    assert "1 peer(s) reciprocate" in message


def test_missing_reciprocal_entry_is_red_and_names_both_sites(tmp_path):
    own, peer = tmp_path / "own", tmp_path / "peer"
    write_registry(own, [str(peer)])
    write_registry(peer, ["/somewhere/else"])
    code, message = linked.check(own)
    assert code == linked.RED
    assert str(peer) in message
    assert "has no entry for" in message


def test_peer_without_any_registry_is_red(tmp_path):
    own, peer = tmp_path / "own", tmp_path / "peer"
    write_registry(own, [str(peer)])
    peer.mkdir(parents=True)
    code, message = linked.check(own)
    assert code == linked.RED
    assert "no registry at" in message


def test_missing_own_registry_is_unknown_never_green(tmp_path):
    code, message = linked.check(tmp_path / "own")
    assert code == linked.UNKNOWN
    assert "UNKNOWN" in message


def test_invalid_own_registry_is_unknown(tmp_path):
    home = tmp_path / "own"
    (home / "health").mkdir(parents=True)
    (home / "health" / "linked-sites.json").write_text('{"version": 2, "sites": []}')
    code, _ = linked.check(home)
    assert code == linked.UNKNOWN


def test_no_peers_is_green(tmp_path):
    own = tmp_path / "own"
    write_registry(own, [])
    code, _ = linked.check(own)
    assert code == linked.GREEN


def test_symlinked_peer_home_still_reciprocates(tmp_path):
    own, peer = tmp_path / "own", tmp_path / "peer"
    alias = tmp_path / "peer-alias"
    write_registry(own, [str(alias)])
    write_registry(peer, [str(own)])
    alias.symlink_to(peer, target_is_directory=True)
    code, _ = linked.check(own)
    assert code == linked.GREEN


def _plant(tmp_path: Path, name: str) -> Path:
    """A site home laid out as <host>/<plant>/<SITE_DIR> with its own pin."""
    home = tmp_path / "host" / name / "site"
    (home / "runtime").mkdir(parents=True)
    (home / "runtime" / "current").symlink_to(home / "release")
    return home


def test_peer_naming_us_without_our_entry_is_red(tmp_path):
    # Inbound half: finest-tunes named us, we did not name it, so its DMs to us
    # were refused at our CLI. The registry was seeded by hand on 2026-12-14.
    own, peer = _plant(tmp_path, "ours"), _plant(tmp_path, "peer")
    write_registry(own, [])
    write_registry(peer, [str(own)])
    code, message = linked.check(own)
    assert code == linked.RED
    assert str(peer) in message
    assert "its DMs to us are refused" in message


def test_mutual_entries_are_green(tmp_path):
    own, peer = _plant(tmp_path, "ours"), _plant(tmp_path, "peer")
    write_registry(own, [str(peer)])
    write_registry(peer, [str(own)])
    code, _ = linked.check(own)
    assert code == linked.GREEN


def test_peer_naming_us_is_ignored_once_we_name_it(tmp_path):
    own, peer = _plant(tmp_path, "ours"), _plant(tmp_path, "peer")
    write_registry(own, [str(peer)])
    write_registry(peer, [str(own)])
    code, message = linked.check(own)
    assert code == linked.GREEN
    assert "1 peer(s) reciprocate" in message

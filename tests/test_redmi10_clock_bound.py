"""Detector: Redmi10 clock_bound presence in space.json (checks/redmi10-clock-bound.py)."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("redmi10_clock_bound", ROOT / "checks/redmi10-clock-bound.py")
cb = importlib.util.module_from_spec(spec)
sys.modules["redmi10_clock_bound"] = cb
spec.loader.exec_module(cb)


def _space(tmp_path, clock_domain=None, node="redmi10"):
    entry = {"node": node}
    if clock_domain is not None:
        entry["clock_domain"] = clock_domain
    path = tmp_path / "body" / "space.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"nodes": [entry]}), encoding="utf-8")
    return path


def test_published_bound_is_green(tmp_path):
    path = _space(tmp_path, {"clock_bound": {"version": 1, "published": True, "relation": "behind"}})
    code, line = cb.evaluate(path)
    assert code == 0 and line.startswith("GREEN:")


def test_absent_bound_is_unknown_not_red(tmp_path):
    path = _space(tmp_path, {"status": "unavailable"})
    code, line = cb.evaluate(path)
    assert code == 3 and "clock_bound absent" in line


def _symlinked_space(tmp_path, document):
    real_body = tmp_path / "real-body"
    real_body.mkdir()
    (real_body / "clock-domain-redmi10.json").write_text(json.dumps(document), encoding="utf-8")
    space = real_body / "space.json"
    space.write_text(json.dumps({"nodes": [{"node": "redmi10", "clock_domain": {"status": "unavailable"}}]}))
    link = tmp_path / "body" / "space.json"
    link.parent.mkdir()
    link.symlink_to(space)
    return link


def test_unknown_names_the_producer_gap_when_source_document_lacks_bound(tmp_path):
    path = _symlinked_space(tmp_path, {"node": "redmi10", "status": "unavailable"})
    code, line = cb.evaluate(path)
    assert code == 3
    assert "has no clock_bound field" in line and "no recurring emitter" in line
    assert "snapshot hop also drops it" in line


def test_unknown_names_the_snapshot_gap_when_source_document_carries_bound(tmp_path):
    path = _symlinked_space(
        tmp_path, {"node": "redmi10", "status": "unavailable",
                   "clock_bound": {"version": 1, "published": True}})
    code, line = cb.evaluate(path)
    assert code == 3
    assert "carries clock_bound" in line and "snapshot hop drops it" in line


def test_malformed_bound_is_red(tmp_path):
    for bound in ({"version": 2, "published": True}, {"version": 1, "published": "yes"}):
        path = _space(tmp_path, {"clock_bound": bound})
        code, line = cb.evaluate(path)
        assert code == 2 and line.startswith("RED:")


def test_missing_file_or_node_is_unknown(tmp_path):
    code, line = cb.evaluate(tmp_path / "body" / "space.json")
    assert code == 3 and "unreadable" in line
    path = _space(tmp_path, {"clock_bound": {"version": 1, "published": True}}, node="note3")
    code, line = cb.evaluate(path)
    assert code == 3 and "no redmi10 node" in line


def test_the_duty_is_declared_with_bounded_timing():
    manifest = json.loads((ROOT / "duties.json").read_text())
    item = next(d for d in manifest["duties"] if d["name"] == "redmi10-clock-bound")
    assert item["resolver"] == "discover"
    assert item["command"][1] == "{repo}/checks/redmi10-clock-bound.py"
    assert item["command"][2:4] == ["--home", "{home}"]
    assert item["every"] == 300 and item["max_age"] >= item["every"] + item["timeout"]
    assert item["max_age"] <= 6 * item["every"]
    assert item.get("red_codes") == [2] and item.get("unknown_codes") == [3]

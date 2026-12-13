"""The sibling-plant delta check reads ready on unreported published work and covered after a mark."""
import importlib.util
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("pub_plant_delta", ROOT / "checks" / "pub-plant-delta.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def _plant(tmp_path, n, push=True):
    origin, clone = tmp_path / "o.git", tmp_path / "c"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
    for i in range(n):
        subprocess.run(["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", f"c{i}"], check=True)
    if push:
        subprocess.run(["git", "-C", str(clone), "push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)
    return {"name": "t", "repo": str(clone), "branch": "main"}


def test_self_test_passes():
    assert check.self_test() == 0


def test_unpushed_commits_do_not_count(tmp_path):
    cfg = {"min_commits": 1, "plants": [_plant(tmp_path, 3, push=False)]}
    rows = check.observe(cfg, {})
    assert rows[0]["state"] == "UNKNOWN" and check.verdict(rows)[0] == 3


def test_below_threshold_is_quiet_and_mark_rejects_unpublished_sha(tmp_path):
    plant = _plant(tmp_path, 2)
    cfg = {"min_commits": 5, "plants": [plant]}
    assert check.verdict(check.observe(cfg, {}))[0] == 0
    cur = tmp_path / "cur.json"
    assert check.mark(cfg, cur, "t", "deadbeef", None) == 3 and not cur.exists()
    assert check.mark(cfg, cur, "nope", None, None) == 3


def test_new_tag_makes_a_plant_ready_even_with_few_commits(tmp_path):
    plant = _plant(tmp_path, 2)
    cur = tmp_path / "cur.json"
    cfg = {"min_commits": 50, "plants": [plant]}
    assert check.mark(cfg, cur, "t", None, "7") == 0
    subprocess.run(["git", "-C", plant["repo"], "tag", "v1"], check=True)
    subprocess.run(["git", "-C", plant["repo"], "push", "-q", "origin", "v1", "HEAD:main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", plant["repo"], "fetch", "-q"], check=True)
    rows = check.observe(cfg, check.load_cursors(cur))
    assert rows[0]["commits"] == 0 and rows[0]["new_tags"] == []  # tag sits on the covered tip
    subprocess.run(["git", "-C", plant["repo"], "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", plant["repo"], "tag", "v2"], check=True)
    subprocess.run(["git", "-C", plant["repo"], "push", "-q", "origin", "v2", "HEAD:main"], check=True, capture_output=True)
    rows = check.observe(cfg, check.load_cursors(cur))
    assert rows[0]["ready"] and rows[0]["new_tags"] == ["v2"]

    assert json.loads(cur.read_text())["t"]["article"] == "7"


def test_rolling_tag_never_makes_a_plant_ready(tmp_path):
    plant = _plant(tmp_path, 1)
    subprocess.run(["git", "-C", plant["repo"], "tag", "latest"], check=True)
    subprocess.run(["git", "-C", plant["repo"], "push", "-q", "origin", "latest"], check=True, capture_output=True)
    cfg = {"min_commits": 5, "plants": [plant]}
    rows = check.observe(cfg, {})
    assert rows[0]["new_tags"] == ["latest"] and rows[0]["ready"] and check.verdict(rows)[0] == 2
    plant["rolling_tags"] = ["latest"]
    rows = check.observe(cfg, {})
    assert rows[0]["new_tags"] == [] and not rows[0]["ready"] and check.verdict(rows)[0] == 0

#!/usr/bin/env python3
"""Detector: a sibling plant has published work that no article of ours covers.

Pub tells readers what Mishe does.  Other plants (a separate checkout, site and
public repository each) do real work too, and until this check nothing told pub
about it: the `pub-publishable-delta` signal the charter names never existed.

For each plant in ``pub-plants.json`` the check counts commits on the plant's
PUBLISHED ref (``origin/<branch>``, read-only ``git``) beyond a cursor.  The
cursor is the commit pub last wrote about, kept in ``SITE/pub/plant-cursors.json``
(site home, gitignored).  A plant is *ready* when it has at least
``min_commits`` unreported commits or a tag the cursor does not contain.  A
plant may name ``rolling_tags`` (e.g. ``latest``): a tag that follows the branch
tip is not a release announcement, so it never makes a plant ready.

Only published commits count: an unpushed commit is not yet a public fact, and
the public repository is the only source pub may quote.  Private data beside a
checkout is never read; this check reads git objects only.

Modes:
  (default)          observe; write ``SITE/pub/plant-delta.json``; print a summary
  --mark NAME [--sha SHA --article ID]
                     record that pub covered NAME up to SHA (default: its published tip)
  --self-test        a controlled failure: a fixture repo must read ready, then
                     covered after --mark, and an unreadable repo must read UNKNOWN

Exit status: 0 nothing waiting, 2 a plant is ready (RED, pub resolves it by
writing and then --mark), 3 the question could not be answered (UNKNOWN).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SUBJECTS = 12


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or f"git {args[0]} failed")
    return out.stdout


def read_plant(plant: dict, cursor: dict | None) -> dict:
    """One plant's unreported published work.  Never raises: a failure is state UNKNOWN."""
    name = plant["name"]
    repo = Path(os.path.expanduser(plant["repo"]))
    ref = f"origin/{plant['branch']}"
    try:
        tip = _git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}").strip()
        base = (cursor or {}).get("sha")
        span = ref
        if base:
            try:
                _git(repo, "merge-base", "--is-ancestor", base, tip)
            except RuntimeError:
                return {"name": name, "state": "UNKNOWN", "why": "cursor is not on the published branch"}
            span = f"{base}..{ref}"
        commits = _git(repo, "log", "--no-merges", "--format=%h %s", span).splitlines()
        covered = set(_git(repo, "tag", "--merged", base).split()) if base else set()
        rolling = set(plant.get("rolling_tags", []))
        tags = [t for t in _git(repo, "tag", "--merged", tip).split() if t not in covered and t not in rolling]
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        return {"name": name, "state": "UNKNOWN", "why": f"unreadable: {exc}"[:200]}
    return {"name": name, "state": "OK", "tip": tip[:12], "commits": len(commits),
            "new_tags": tags, "subjects": commits[:SUBJECTS]}


def load_cursors(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def observe(config: dict, cursors: dict) -> list:
    rows = [read_plant(p, cursors.get(p["name"])) for p in config["plants"]]
    for r in rows:
        r["ready"] = r["state"] == "OK" and (r["commits"] >= config["min_commits"] or bool(r["new_tags"]))
    return rows


def verdict(rows: list) -> tuple[int, str]:
    ready = [r for r in rows if r["ready"]]
    unknown = [r for r in rows if r["state"] != "OK"]
    parts = [f"{r['name']} ready: {r['commits']} unreported commits"
             + (f", tags {','.join(r['new_tags'])}" if r["new_tags"] else "") for r in ready]
    parts += [f"{r['name']} UNKNOWN: {r['why']}" for r in unknown]
    if ready:
        return 2, "; ".join(parts)
    if unknown:
        return 3, "; ".join(parts)
    return 0, "no plant has unreported published work: " + ", ".join(
        f"{r['name']}={r['commits']}" for r in rows)


def mark(config: dict, cursors_path: Path, name: str, sha: str | None, article: str | None) -> int:
    plant = next((p for p in config["plants"] if p["name"] == name), None)
    if plant is None:
        print(f"unknown plant {name!r}", file=sys.stderr)
        return 3
    repo = Path(os.path.expanduser(plant["repo"]))
    try:
        full = _git(repo, "rev-parse", "--verify", (sha or f"origin/{plant['branch']}") + "^{commit}").strip()
        _git(repo, "merge-base", "--is-ancestor", full, f"origin/{plant['branch']}")
    except RuntimeError as exc:
        print(f"cannot mark: {exc}", file=sys.stderr)
        return 3
    cursors = load_cursors(cursors_path)
    cursors[name] = {"sha": full, "article": article, "at": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime())}
    cursors_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cursors_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cursors, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, cursors_path)
    print(f"marked {name} covered to {full[:12]}")
    return 0


def self_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        origin, clone = td / "o.git", td / "c"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True)
        env = ["-c", "user.name=t", "-c", "user.email=t@t"]
        for i in range(3):
            subprocess.run(["git", "-C", str(clone), *env, "commit", "-q", "--allow-empty", "-m", f"c{i}"], check=True)
        subprocess.run(["git", "-C", str(clone), "push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)
        cfg = {"min_commits": 3, "plants": [{"name": "t", "repo": str(clone), "branch": "main"},
                                            {"name": "gone", "repo": str(td / "nope"), "branch": "main"}]}
        cur = td / "cursors.json"
        rows = observe(cfg, load_cursors(cur))
        ok = rows[0]["ready"] and rows[1]["state"] == "UNKNOWN" and verdict(rows)[0] == 2
        assert mark(cfg, cur, "t", None, "1") == 0
        rows = observe(cfg, load_cursors(cur))
        ok = ok and not rows[0]["ready"] and rows[0]["commits"] == 0 and verdict(rows)[0] == 3
        print("self-test", "PASS" if ok else "FAIL")
        return 0 if ok else 2


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--home", default=os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME"))
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--mark")
    ap.add_argument("--sha")
    ap.add_argument("--article")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args(argv)
    if args.self_test:
        return self_test()
    if not args.home:
        print("no site home", file=sys.stderr)
        return 3
    try:
        config = json.loads((Path(args.repo) / "pub-plants.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"pub-plants.json unreadable: {exc}", file=sys.stderr)
        return 3
    cursors_path = Path(args.home) / "pub" / "plant-cursors.json"
    if args.mark:
        return mark(config, cursors_path, args.mark, args.sha, args.article)
    rows = observe(config, load_cursors(cursors_path))
    report = Path(args.home) / "pub" / "plant-delta.json"
    report.write_text(json.dumps({"rows": rows}, indent=1) + "\n", encoding="utf-8")
    code, text = verdict(rows)
    print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())

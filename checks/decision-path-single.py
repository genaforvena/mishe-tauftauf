#!/usr/bin/env python3
"""Acceptance check for the retired judge paths and the single decision transport.

The old completions_judge/laya_judge/laya_review modules called a decision model
through their own paths. ``decision_provider.py`` is the one transport that
remains. This checks the source state, not a commit subject: a deletion commit
can carry any title, and a title can mention a file without deleting it.

Exit 0: the retired files are gone and one System One transport remains.
Exit 1: the goal is not met (a retired file reappeared, the transport is gone,
        another module carries the endpoint, or the protocol set changed).
Exit 2: the source cannot be evaluated; the initiative stays UNKNOWN.
"""
import argparse
import ast
import sys
from pathlib import Path

RETIRED = (
    "src/mishe_tauftauf/completions_judge.py",
    "src/mishe_tauftauf/laya_judge.py",
    "src/mishe_tauftauf/laya_review.py",
    "docs/completions-judge.md",
    "tests/test_completions_judge.py",
    "tests/test_laya_review.py",
)
TRANSPORT = "src/mishe_tauftauf/decision_provider.py"
ENDPOINT = "/v1/systemone"
PROTOCOLS = "PROTOCOLS"
# One protocol, two address prefixes: RouterAI serves it under /api, NVIDIA and local servers do not.
EXPECTED = frozenset({"systemone", "systemone-v1"})


def _protocol_value(tree):
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else ([node.target] if isinstance(node, ast.AnnAssign) else [])
        if not any(isinstance(t, ast.Name) and t.id == PROTOCOLS for t in targets):
            continue
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset" and value.args:
            value = value.args[0]
        if isinstance(value, (ast.Set, ast.Tuple, ast.List)):
            items = [e.value for e in value.elts if isinstance(e, ast.Constant)]
            if len(items) == len(value.elts) and all(isinstance(v, str) for v in items):
                return frozenset(items)
    return None


def evaluate(repo):
    """(0 | 1 | 2, reason) for a checkout; never raises."""
    try:
        if not repo.is_dir():
            return 2, f"repo missing: {repo}"
        package = repo / "src" / "mishe_tauftauf"
        if not package.is_dir():
            return 2, f"no source tree: {package}"
        present = [name for name in RETIRED if (repo / name).exists()]
        if present:
            return 1, "retired path present: " + ", ".join(present)
        transport = repo / TRANSPORT
        if not transport.is_file():
            return 1, f"single transport missing: {TRANSPORT}"
        package = repo / "src" / "mishe_tauftauf"
        sources = sorted(package.glob("*.py"))
        if not sources:
            return 2, f"no source files in {package}"
        endpoint_modules = []
        for source in sources:
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            if source != transport and ENDPOINT in source.read_text(encoding="utf-8"):
                endpoint_modules.append(source.relative_to(repo).as_posix())
            if source == transport:
                protocols = _protocol_value(tree)
                if protocols is None:
                    return 2, "cannot read PROTOCOLS from the transport"
                if protocols != EXPECTED:
                    return 1, f"transport protocols are {sorted(protocols)!r}, expected {sorted(EXPECTED)!r}"
        if endpoint_modules:
            return 1, "another module carries the endpoint: " + ", ".join(endpoint_modules)
        return 0, "retired paths absent; one systemone transport"
    except (OSError, ValueError, SyntaxError, UnicodeError) as exc:
        return 2, f"cannot evaluate source: {exc}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args(argv)
    status, reason = evaluate(args.repo)
    print(f"{'DONE' if status == 0 else 'OPEN' if status == 1 else 'UNKNOWN'}: {reason}")
    return status


if __name__ == "__main__":
    sys.exit(main())

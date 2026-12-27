"""Small patch gate: exact scoped bytes, tests, System 1 review, activation/revert."""
from __future__ import annotations
import argparse
import ast
import functools
import base64
import difflib
from datetime import datetime, timezone
from contextlib import contextmanager
import fcntl
import hashlib
import json
import math
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

from . import consumer_fence
from .argv_text import command_for_tree, decode_argv, inline_mishe_imports
from .patch_text import (decode_b64_text, decode_lossy, decode_review_response,
                         import_candidates, in_package, is_python, last_segment, module_file,
                         reviewable_text, source_parts, split_lines, split_lines_keepends)
from .git_base_text import committed_snapshot
from .observations import validate_slug
from .post_check import _save, _worker
from .wall import settings

WORKER_SETTLE_SECONDS = 60
"""Extra outer budget so the reviewer can settle after its own model-call budget."""
def verified_delivery(record: dict) -> bool:
    """A patch record that is a verified delivery, not merely a set boolean.

    ``verify`` writes ``delivery_verified=True`` together with the
    ``verification`` digest and time, and no other producer sets the boolean
    true, so the binding is the evidence and the boolean alone is not. A record
    carrying only the flag is a hand-edit or a torn write; every consumer shares
    this test so none renders or counts it as verified delivery
    (docs/wall-coordination.md: "Only a successful exercise records
    ``delivery_verified=true``, the exact patch digest and verification time").
    """
    return bool(record.get("delivery_verified")) and isinstance(record.get("verification"), dict)


def snapshot(path):
    if path.is_symlink():
        raise ValueError(f"symlink cannot be a patch target: {path}")
    return {"bytes": base64.b64encode(path.read_bytes()).decode(), "mode": path.stat().st_mode & 0o777} if path.exists() else None


_UNSET = object()


def restore(path, value, expected=_UNSET):
    current = snapshot(path)
    if expected is not _UNSET and current != expected:
        raise ValueError(f"runtime target changed before replacement: {path}")
    if value is None:
        if current is not None:
            path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name("." + path.name + ".wall-patch")
        temporary.write_bytes(base64.b64decode(value["bytes"]))
        temporary.chmod(value["mode"])
        temporary.replace(path)


def location(home, identity):
    validate_slug(identity)
    return home / "patches" / f"{identity}.json"


@contextmanager
def lock(home):
    with (home / ".wall-patch.lock").open("a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def refuse_inside_own_wake(home):
    """Refuse activation from inside a wake while that wake holds the dispatch lock.

    A wake holds the dispatch lock for its whole run.  An apply or revert that
    runs inside it can only wait for the lock its own wake will not release
    until the apply returns, so it times out and aborts without applying (seen
    2026-11-08 08:42Z and 09:12Z).  Inside a wake the lock is busy by
    definition, so the refusal is immediate instead of a long wait.  Outside a
    wake, or when the lock is free, activation proceeds.
    """
    if not os.environ.get("MISHE_WAKE_KEY"):
        return
    from .core.state import DispatchStore
    with DispatchStore(Path(home) / "dispatch").lock_path.open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError(
                f"activation refused: wake {os.environ['MISHE_WAKE_KEY']} holds the dispatch lock; "
                "run the delivery after the wake settles (mishe release request or a later wake)"
            ) from None
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def status(home, identity):
    return json.loads(location(home, identity).read_text())


PATCHABLE_DOTFILES = frozenset({".gitignore"})
"""Tracked repository-root dotfiles a patch may name; every other dot path (hidden dirs, .git, site state) stays refused."""


def target(root, name):
    path = root / name
    hidden = name.startswith(".") and name not in PATCHABLE_DOTFILES
    if Path(name).is_absolute() or ".." in Path(name).parts or hidden or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"invalid patch path: {name}")
    return path


RUN_TIMEOUT_S = 300
TEST_TIMEOUT_S = 1500
"""The deterministic check is the whole suite on the exact bytes (about 8 minutes), not a sample."""
# Observe drains old in-memory consumers, arms the next-due timer once more, then waits for stale
# active invocations on the earlier pin (pin_observation.observe). Review of fcde6977 found a 600 s
# kill reverted a correct delivery whose two bounded drains plus re-arm exceed it. pin_observation
# now enforces OBSERVE_BUDGET_S with ONE monotonic deadline shared by check_units, both bounded waits,
# the inventory and the re-arm; it fails closed with diagnostics when that budget is gone. This kill
# is only a hang net, set strictly above the enforced budget so it never kills a slow-but-correct pin.
OBSERVE_ARM_S = 60              # work_boundary.invoke_arm_consumer's systemctl start timeout
OBSERVE_FIXED_MARGIN_S = 120    # unit shows with reload retries, arm prop shows, dual-probe and wrapper checks
OBSERVE_BUDGET_S = 2 * consumer_fence.DRAIN_TIMEOUT_S + OBSERVE_ARM_S + OBSERVE_FIXED_MARGIN_S
OBSERVE_KILL_MARGIN_S = 60      # hang net above the enforced budget: only an uninterruptible hang reaches it
OBSERVE_TIMEOUT_S = OBSERVE_BUDGET_S + OBSERVE_KILL_MARGIN_S


def run(home, identity, label, command, timeout=RUN_TIMEOUT_S, *, cwd=None):
    if not command or not all(isinstance(x, str) for x in command):
        raise ValueError("command must be a nonempty argument list")
    out = home / "patches" / f"{identity}-{label}.log"
    try:
        result = subprocess.run(command, cwd=cwd or home.parent, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        # Preserve what the check produced before the kill, then re-raise unchanged: a
        # timeout previously wrote no log at all, leaving the record with only the exception.
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes((exc.output or b"") + b"\nSTDERR\n" + (exc.stderr or b""))
        raise
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(result.stdout + b"\nSTDERR\n" + result.stderr)
    return {"command": command, "code": result.returncode, "log": str(out)}


@contextmanager
def _check_tree(home, files):
    """Run checks against a private tree with the recorded manifest bytes.

    Shared-checkout commands can observe a peer commit made during the check and
    accidentally certify those new bytes. A detached worktree freezes the rest of
    the check's source at its starting HEAD; the manifest's recorded `after`
    snapshots are then overlaid because they may be the uncommitted patch itself.
    Synthetic layouts without Git retain their historical direct execution path.
    """
    repo = home.parent
    root = repo
    git = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-dir"],
                         capture_output=True)
    if git.returncode:
        yield repo
        return
    with tempfile.TemporaryDirectory(prefix="mishe-wall-check-") as temporary:
        tree = Path(temporary) / "source"
        subprocess.run(["git", "-C", str(root), "worktree", "add", "--detach", str(tree), "HEAD"],
                       check=True, capture_output=True)
        try:
            for name, values in files.items():
                restore(target(tree, name), values["after"])
            # The virtualenv is ignored build state, not source. Commands such as
            # `env PYTHONPATH=src .venv/bin/pytest` still need its interpreter.
            venv = root / ".venv"
            if venv.exists():
                (tree / ".venv").symlink_to(venv, target_is_directory=True)
            yield tree
        finally:
            subprocess.run(["git", "-C", str(root), "worktree", "remove", "--force", str(tree)],
                           check=True, capture_output=True)


def command_artifacts(home, commands, cwd=None):
    """Bind owned command scripts; system executables are outside the scoped patch.

    Relative argv resolves against ``cwd`` (the directory the command really runs in;
    defaults to the live checkout). Absolute owned scripts are bound wherever they sit."""
    base = Path(cwd) if cwd is not None else home.parent
    roots = {base.resolve(), home.parent.resolve()}
    artifacts = {}
    for command in commands:
        if command is None:
            continue
        if not command or not all(isinstance(x, str) for x in command):
            raise ValueError("delivery command must be a nonempty argument list")
        skip_next = False
        for arg in command:
            if skip_next:
                skip_next = False
                continue
            if arg in {"-c", "-m"}:
                skip_next = True
                continue
            path = Path(arg)
            if not path.is_absolute():
                path = base / path
            if any(path.resolve().is_relative_to(root) for root in roots) and path.is_file():
                artifacts[str(path.resolve())] = snapshot(path)
    return artifacts


def delivery_plan(home, activate, observe, revert_observe=None, revert=None):
    """``revert`` is the argv that restores the old consumer pin. Absent, the
    revert re-runs ``activate`` (legacy plans, which were recorded that way)."""
    plan = {"activate": activate, "observe": observe, "revert_observe": revert_observe}
    if revert is not None:
        plan["revert"] = revert
    plan["artifacts"] = command_artifacts(home, [activate, observe, revert_observe, revert])
    return plan


def validate_plan(home, record, activate, observe):
    plan = record["delivery_plan"]
    if plan != delivery_plan(home, activate, observe, plan.get("revert_observe"), revert=plan.get("revert")):
        raise ValueError("delivery command or script changed since review; recheck")


def _in_checkout(home, arg):
    path = Path(arg)
    return path if path.is_absolute() else home.parent / path


def _executable(home, command):
    """Resolve the program and a script argument as ``run`` will, without running it.

    ``run`` executes with cwd = the checkout, so a relative path is resolved
    there. A missing program or script must fail before admission, not after
    the runtime bytes have moved.
    """
    if not command or not all(isinstance(x, str) for x in command):
        raise ValueError("command must be a nonempty argument list")
    words = list(command)
    if words[0] == "env":
        words = words[1:]
        while words and "=" in words[0]:
            words = words[1:]
    if not words:
        raise ValueError(f"command has no program: {command}")
    program = words[0]
    if "/" in program:
        found = _in_checkout(home, program)
        if not (found.is_file() and os.access(found, os.X_OK)):
            raise ValueError(f"program is not an executable file: {program}")
    elif shutil.which(program) is None:
        raise ValueError(f"program is not on PATH: {program}")
    if Path(program).name in {"bash", "sh"} or Path(program).name[:6] == "python":
        for arg in words[1:]:
            if arg in {"-c", "-m"}:
                break
            if arg[:1] == "-":
                continue
            if "/" in arg or Path(arg).suffix in (".sh", ".py"):
                if not _in_checkout(home, arg).is_file():
                    raise ValueError(f"script not found: {arg}")
            break


def preflight(home, plan):
    """Every delivery command in a plan must resolve before any admission or effect."""
    for key in ("activate", "observe", "revert_observe", "revert"):
        if plan.get(key) is not None:
            _executable(Path(home), plan[key])


def patch_hash(record):
    return hashlib.sha256(json.dumps({name: values["after"] for name, values in record["files"].items()}, sort_keys=True).encode()).hexdigest()


def _worker_timeout(config) -> float:
    """Outer review budget: the configured budget plus settle slack."""
    chosen = config.get("timeout_seconds", 295)
    if isinstance(chosen, bool) or not isinstance(chosen, (int, float)) or not math.isfinite(chosen) or not 0 < chosen <= 600:
        raise ValueError("review timeout_seconds must be finite and in (0, 600]")
    return float(chosen) + WORKER_SETTLE_SECONDS


def base_snapshot(root, base, name):
    """Committed bytes of ``name`` at ``base``: the "before" of a patch whose
    working tree already equals HEAD. Without this, before == after and the
    review diff is empty for a committed change."""
    target(root, name)
    return committed_snapshot(root, base, name)


def committed_or_none(root, name):
    """Bytes ``name`` has at HEAD, or None when ``root`` has no readable HEAD.

    The delivered artifact is a commit, so a manifest file's reviewed bytes can be
    read back from HEAD. A unit-test layout is not a Git checkout; there the caller
    keeps the strict working-tree comparison.
    """
    try:
        return committed_snapshot(root, "HEAD", name)
    except ValueError:
        return None


def tree_drifted(root, name, after):
    """Has the shared checkout's ``name`` left the reviewed ``after`` bytes?

    ``after`` is the reviewed snapshot. A tree that now equals HEAD's committed
    bytes is a peer's commit during the check window, not drift of the delivered
    bytes: what is delivered is the commit, ``activate`` materializes the release
    worktree from it, and ``bind_reviewed_source`` binds that worktree to
    ``after``. Only an uncommitted local write to the path, or a layout with no
    readable HEAD, is drift.
    """
    current = snapshot(target(root, name))
    if current == after:
        return False
    committed = committed_or_none(root, name)
    # Git records only the executable bit, so umask can leave the checkout mode
    # different from the committed one; the commit's content is what a peer's
    # commit moved, and mode drift is neither readable nor delivered here.
    return committed is None or current is None or current["bytes"] != committed["bytes"]


def prepare(home, identity, paths, base=None):
    with lock(home):
        path = location(home, identity)
        if path.exists():
            raise ValueError("patch already prepared")
        runtime = Path(settings(home)["runtime"]).resolve()
        if runtime == home.parent.resolve():
            raise ValueError("runtime snapshot must be separate from shared checkout")
        files = {name: {"before": base_snapshot(home.parent, base, name) if base else snapshot(target(home.parent, name)),
                        "runtime_before": snapshot(target(runtime, name))} for name in paths}
        if not files:
            raise ValueError("empty patch")
        record = {"phase": "prepared", "runtime": str(runtime), "files": files,
                  "prepared_at": datetime.now(timezone.utc).isoformat()}
        if base:
            record["base"] = base
        _save(path, record)


# The reviewer needs what the patch calls and what calls the changed code, not
# whole modules: a 400 KB module hides the one caller under unrelated text, yet
# a reviewer that cannot see a caller answers unknown. So each name the patch
# imports from the package is sent as its definition, and each changed
# definition is sent as bounded windows around its call sites.
CONTEXT_EXCERPT_BYTES = 256_000  # at 12 000 twelve call-path modules were cut; at 48 000 wall.py still was; at 64 000 the 415 KB discovery.py was hard-cut and 716afa9d came back unknown; 256 000 fits it reduced (255,250 bytes, request 1,076,388 of 1,750,000)
_CONTEXT_TOTAL_FLOOR = 640_000  # 7b705c2e's full context measured 565 KB with every entry whole
CONTEXT_TOTAL_BYTES = _CONTEXT_TOTAL_FLOOR
MAX_REVIEW_REQUEST_BYTES = 1_750_000
CONTEXT_REQUEST_HEADROOM_BYTES = 200_000  # leave room for request envelope, evidence, diffs and test output


def context_total_bytes():
    """How much symbol context to keep before the request-level trim.

    The fixed 640 KB floor left 310 KB of transport headroom unused while
    needed imported modules were named omitted (8d518d3e9d79 review). Use the
    transport budget minus envelope headroom, but never below the measured
    floor so a smaller transport cap cannot shrink context unexpectedly.
    A non-default CONTEXT_TOTAL_BYTES override (tests/emergency tightening) wins.
    """
    derived = max(_CONTEXT_TOTAL_FLOOR, MAX_REVIEW_REQUEST_BYTES - CONTEXT_REQUEST_HEADROOM_BYTES)
    if CONTEXT_TOTAL_BYTES != _CONTEXT_TOTAL_FLOOR:
        return CONTEXT_TOTAL_BYTES
    return derived
# Changed files at or below this size also carry their after-text next to the diff.
# 65_536 cut the rest of a changed file the reviewer named: 6ba7e300's
# tools/map_tiles.py (75,871 bytes, 1,312-byte diff) was judged unknown for the
# "rest of learned_prior_line" it could not see. 131_072 adds 216,698 bytes on
# that record (request 460,017 -> 686,358), still inside MAX_REVIEW_REQUEST_BYTES.
MAX_CHANGED_AFTER_TEXT_BYTES = 131_072
"""Complete JSON transport ceiling, including full patch evidence and context.

Claude rejected the 15a8b159 review at its 1M-token prompt limit. A replay of
the full release assembled about 2.41 MB. Removing every symbol excerpt still
left about 1.77 MB because twelve unchanged files referenced by changed docs
were in the manifest. Those references and symbol excerpts are optional, with
each omission named. The gate refuses mandatory evidence above the ceiling
before the model call.
"""
CALLER_SITES = 200  # 7fd9252b's changed `main` has 109 sites: truncated at 60 (context_complete false, review unknown), complete at 200 for 15 KB more of a 1.75 MB request
CALLER_TOTAL_SITES = 600  # windows summed across all changed names: CONTEXT_TOTAL_BYTES (640_000) is the real ceiling, so a per-symbol cap of 200 let three broad names alone fill it and omit imported definitions
CALLER_RADIUS = 2
RESOLVE_HOPS = 2


def _definitions(text):
    """Source text of every def, class and top-level assignment, by dotted name."""
    found = {}

    def walk(nodes, prefix):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                found[prefix + node.name] = ast.get_source_segment(text, node) or ""
                walk(node.body, prefix + node.name + ".")
            elif isinstance(node, ast.Assign) and not prefix:
                # A tuple target (`A, B = ...`) binds each name to the same line;
                # reading only plain Name targets called such constants unresolved.
                for target in node.targets:
                    elts = target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]
                    for name in elts:
                        if isinstance(name, ast.Name):
                            found[name.id] = ast.get_source_segment(text, node) or ""
            elif isinstance(node, ast.AnnAssign) and not prefix and isinstance(node.target, ast.Name):
                found[node.target.id] = ast.get_source_segment(text, node) or ""

    walk(ast.parse(text).body, "")
    return found


def _imported_names(name, text):
    """(package module, name) for each name a patched file imports from the package."""
    owner = source_parts(name)
    pairs = []
    for node in ast.walk(ast.parse(text)):
        if not isinstance(node, ast.ImportFrom):
            continue
        parts = owner[:-1]
        for _ in range(max(node.level - 1, 0)):
            parts = parts[:-1]
        if node.level:
            module = ".".join(parts + ([node.module] if node.module else []))
        else:
            module = node.module or ""
        if not module or not in_package(module):
            continue
        pairs.extend((module, alias.name) for alias in node.names if alias.name != "*")
    return pairs


def _definition_diff(record):
    """(changed, removed) names between the base and the patched bytes. A removed
    name still matters: a deleted symbol with a surviving caller is exactly what
    the reviewer must see."""
    changed, removed = set(), set()
    for name, values in record["files"].items():
        if not is_python(name):
            continue
        try:
            after = _definitions(decode_b64_text(values["after"]["bytes"])) if values["after"] else {}
            before = _definitions(decode_b64_text(values["before"]["bytes"])) if values["before"] else {}
        except SyntaxError:
            continue  # named as unresolved by symbol_context
        changed.update(last_segment(qual) for qual, text in after.items() if before.get(qual) != text)
        removed.update(last_segment(qual) for qual in before if qual not in after)
    return changed | removed, removed


def _changed_names(record):
    """Names whose definition differs between the base and the patched bytes."""
    return _definition_diff(record)[0]


def _context_module_file(root, src, dotted):
    """The file for a `dotted` module name, under src/ or a repo-root corpus.

    ``patch_text.module_file`` looks only under ``src/mishe_tauftauf``. A module the
    caller corpus reads from ``root/tools``, ``root/checks`` or ``root/tests``
    (imported by dotted name, ``from mishe_tauftauf import <tool>``, or a bare
    ``import <tool>`` after a ``sys.path`` insert) resolved to nothing there and
    was dropped from the review silently. The fallback keeps the same dotted tail
    under each corpus root, so it names a file only where the corpus already
    searches.
    """
    path = module_file(src, dotted)
    if path is not None:
        return path
    prefix = "mishe_tauftauf."
    relative = (dotted[len(prefix):] if dotted[: len(prefix)] == prefix else dotted).replace(".", "/") + ".py"
    for base in (root / "tools", root / "checks", root / "tests", root):
        candidate = base / relative
        if candidate.is_file():
            return candidate
    return None


def _resolve_export(root, src, module, alias, patched, depth=0):
    """(repo path, definition text) for `alias` as seen through `module`.

    A name the module only re-exports (`from .impl import alias`) is followed one
    import hop at a time, up to a small depth, so the reviewer gets the definition.
    """
    path = _context_module_file(root, src, module)
    if path is None or path.relative_to(root).as_posix() in patched:
        return None
    rel = path.relative_to(root).as_posix()
    text = decode_lossy(path.read_bytes())
    try:
        defs = _definitions(text)
        imports = _imported_names(rel, text)
    except SyntaxError:
        return None  # a broken dependency is named as unresolved, never raised
    if alias in defs:
        return rel, defs[alias]
    if depth >= RESOLVE_HOPS:
        return None
    for next_module, next_alias in imports:
        if next_alias == alias and next_module != module:
            found = _resolve_export(root, src, next_module, next_alias, patched, depth + 1)
            if found is not None:
                return found
    return None


@functools.lru_cache(maxsize=512)
def _parsed(text):
    try:
        return ast.parse(text)
    except SyntaxError:
        return None


def _alias_root(node):
    """The root name of a dotted value chain (`a.b.c` -> `a`), or None."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _own_references(text, wanted):
    """Bare uses of the `wanted` names a module defines itself, as {name: use lines}.

    ``_reference_index`` requires an import, which is right for another module but
    not for the defining one: ``_eligible(x)`` beside ``def _eligible`` is a real
    call with no import. Only top-level definitions and assignments count.
    """
    tree = _parsed(text)
    if tree is None:
        return {}
    defined = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
    names = defined & set(wanted)
    uses = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in names:
            uses.setdefault(node.id, set()).add(node.lineno - 1)
    return uses


def _reference_index(text, wanted, corpus_modules=()):
    """Per-file map of the `wanted` names a file references, with use lines.

    One parse and one walk answer every changed symbol at once. Asking
    ``_symbol_references`` per symbol re-walked (and, past the 512-entry parse
    cache, re-parsed) the whole corpus for every name: a 2026-11-17 release
    changing 231 names over a 562-file corpus parsed ~7 MB 231 times and held a
    review unit at one core for 20 minutes. A reference is any of: a
    ``from``-import of the name in this file, at package depth, whose uses count;
    an attribute use `module.name` where `module` is bound to a package submodule
    (``from mishe_tauftauf import early_floor`` then ``early_floor._own_cgroup``);
    or a string constant exactly naming it (``monkeypatch.setattr(mod, "name", ...)``).
    ``corpus_modules`` names repo-root modules (``import map_tiles`` in tools/),
    whose bare imports bind the same kind of alias.
    A file that merely uses the bare name without importing it does not count.

    The per-file walk is cached by file text: a corpus file is parsed and walked
    once per process, not once per reviewed record (716 files per record at
    ~9 s, measured 2026-12-11).
    """
    imported, bare, attr = _reference_summary(text, tuple(sorted(corpus_modules)))
    # Bare-name uses count only for from-imported names; attribute and string
    # uses (`module.name`, `setattr(mod, "name", ...)`) count by construction.
    lines = {name: bare.get(name, set()) | attr.get(name, set()) for name in imported & set(wanted)}
    lines.update({name: attr[name] for name in attr if name in wanted and name not in imported})
    return {name: sorted(lines[name]) for name in lines}


@functools.lru_cache(maxsize=4096)
def _reference_summary(text, corpus_modules):
    """(imported, bare, attr) for one file text, independent of the wanted names.

    The ordering rules of the walk are decided here, at visit time, so filtering
    by `wanted` afterwards gives exactly what a wanted-filtered walk would have:
    an attribute or string counts only when an alias was already bound when it
    was visited, and a bare name is kept only for names the file imports.
    """
    tree = _parsed(text)
    if tree is None:
        return set(), {}, {}
    corpus_modules = set(corpus_modules)
    imported, bare, attr, aliases = set(), {}, {}, set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level or in_package(node.module or ""):
                for alias in node.names:
                    imported.add(alias.name)
                    bare.setdefault(alias.name, set()).add(node.lineno - 1)
                    # A submodule named here (`from pkg import sub`) binds a
                    # name through which attribute uses reach the package.
                    aliases.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if in_package(alias.name) or alias.name in corpus_modules:
                    # A bare `import pkg.sub` binds the root `pkg`; source_parts
                    # is for patched src/ paths and returns [] for dotted names.
                    # A tools/ script's `import map_tiles` binds that module the
                    # same way after its sys.path insert.
                    dot = alias.name.find(".")
                    aliases.add(alias.asname or (alias.name[:dot] if dot >= 0 else alias.name))
        elif isinstance(node, ast.Attribute):
            if _alias_root(node.value) in aliases:
                attr.setdefault(node.attr, set()).add(node.lineno - 1)
        elif isinstance(node, ast.Constant):
            if aliases and isinstance(node.value, str):
                attr.setdefault(node.value, set()).add(node.lineno - 1)
        elif isinstance(node, ast.Name):
            bare.setdefault(node.id, set()).add(node.lineno - 1)
    return imported, bare, attr


def _statement_names(node):
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


def _defined_names(node):
    """Names a top-level statement defines: a def, a class, or plain assignment targets."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    if isinstance(node, ast.Assign):
        return {target.id for target in node.targets if isinstance(target, ast.Name)}
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return {node.target.id}
    return set()


def _reduce_definition(text, wanted):
    """(text, kept_bytes, cut_bytes, hard_cut) for one imported definition.

    A definition within the excerpt cap is sent whole. An oversized one keeps its
    header (signature and docstring) and each body statement that names something
    the patch changes or imports; every other run of statements becomes a one-line
    note with its line range and byte count, so the reviewer sees what was left
    out. Only a definition that still does not fit after that is hard-cut, and that
    cut is named as truncated.
    """
    if len(text) <= CONTEXT_EXCERPT_BYTES:
        return text, len(text.encode()), 0, False
    tree = _parsed(text)
    if tree is None or not tree.body:
        cut = text[:CONTEXT_EXCERPT_BYTES]
        return cut, len(cut.encode()), len(text.encode()) - len(cut.encode()), True
    lines = split_lines_keepends(text)
    # A definition is reduced inside its body. A whole module (a submodule imported with
    # `from . import sub`, which is never one definition) is reduced at its top level,
    # so an import or a docstring first statement no longer forces a hard cut.
    owner = tree.body[0]
    module = not isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    body, indent = (tree.body, "") if module else (owner.body, "    ")
    # Header: signature plus docstring when the first statement is one.
    statements = list(body)
    header_end = 0 if module else len(lines)
    if body:
        first = body[0]
        is_doc = (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                  and isinstance(first.value.value, str))
        if is_doc:
            header_end = first.end_lineno
            statements = body[1:]
        elif not module:
            header_end = first.lineno - 1
    head = lines[:header_end]
    head_budget = CONTEXT_EXCERPT_BYTES // 4
    head_bytes = sum(len(item.encode()) for item in head)
    if head_bytes > head_budget:
        # An oversized header (a long docstring) keeps its first lines within a quarter of
        # the excerpt cap and names the rest, so the statements the patch uses still fit.
        used, keep = 0, 0
        while keep < len(head) and used + len(head[keep].encode()) <= head_budget:
            used += len(head[keep].encode())
            keep += 1
        head = head[:keep] + [f"{indent}# header lines {keep + 1}-{header_end} ({head_bytes - used} bytes) omitted: documentation beyond the excerpt budget\n"]
    keep_stmt = []
    for stmt in statements:
        # Inside a whole module a statement is kept when it defines a wanted name; a function
        # that merely calls one is not the definition the reviewer needs. Inside a definition,
        # a statement that names a wanted name is kept as before.
        keep = isinstance(stmt, (ast.Import, ast.ImportFrom)) or _defined_names(stmt) & wanted or (not module and _statement_names(stmt) & wanted)
        keep_stmt.append(keep)
    if module:
        # One callee level: a kept top-level definition may call a sibling
        # definition that the patch did not name. Keeping that callee lets the
        # reviewer see the path a kept entry point actually runs (8d518d3e9d79:
        # promote kept, _promote omitted). Only one level to bound growth.
        callee_names = set()
        for stmt, keep in zip(statements, keep_stmt):
            if keep:
                callee_names.update(_statement_names(stmt) - _defined_names(stmt))
        if callee_names:
            for index, stmt in enumerate(statements):
                if not keep_stmt[index] and _defined_names(stmt) & callee_names:
                    keep_stmt[index] = True
    kept = ["".join(head)]
    run = []  # consecutive omitted statements: (first line, last line, bytes)
    def flush():
        if run:
            first_line, last_line = run[0][0], run[-1][1]
            size = sum(item[2] for item in run)
            kept.append(f"{indent}# omitted lines {first_line}-{last_line} ({size} bytes): no name the patch changes or imports\n")
            run.clear()
    for stmt, keep in zip(statements, keep_stmt):
        segment = "".join(lines[stmt.lineno - 1:stmt.end_lineno])
        if keep:
            flush()
            kept.append(segment)
        else:
            run.append((stmt.lineno, stmt.end_lineno, len(segment.encode())))
    flush()
    result = "".join(kept)
    kept_bytes = len(result.encode())
    cut = max(len(text.encode()) - kept_bytes, 0)
    if len(result) > CONTEXT_EXCERPT_BYTES:
        result = result[:CONTEXT_EXCERPT_BYTES]
        return result, len(result.encode()), len(text.encode()) - len(result.encode()), True
    return result, kept_bytes, cut, False


def _attribute_uses(sources, alias):
    """Attribute names the patch reads through `alias` (`alias.name`, `alias.sub.name`).

    The root of the chain is what an import binds: `import map_tiles` binds
    `map_tiles`, so `map_tiles.prior.night` reads `night` through it just as
    `map_tiles.night` does. Matching only a one-level `alias.name` missed the
    deeper reads and reduced an imported module to its imports and docstring.
    """
    names = set()
    for _, encoded in sources:
        try:
            tree = ast.parse(decode_b64_text(encoded))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and _alias_root(node.value) == alias:
                names.add(node.attr)
    return names


def symbol_context(home, record):
    """Read-only excerpts a reviewer needs: definitions the patch imports and
    bounded call-site windows for each changed definition in the reviewed tree.

    Anything omitted, cut or unresolved is named, so the reviewer can see the
    context is incomplete instead of assuming it is whole.
    """
    # An asynchronous review of a delivered release reads a snapshot that can
    # lag HEAD. Caller windows and imported definitions must come from that
    # same tree as the patch's after bytes: a HEAD-era caller can reference a
    # symbol added after the snapshot, producing a concrete-looking finding
    # about an impossible state (0c56b9b4, 2026-11-18).
    tree = record.get("tree")
    if tree is None:
        root = home.parent
        caller_source = "shared checkout at review time"
        origin = f"{caller_source}; patch files use their after bytes"
    else:
        root = Path(tree)
        if not root.is_dir():
            raise ValueError(f"reviewed tree is missing: {root}")
        caller_source = f"reviewed tree {record.get('sha', 'unknown sha')}"
        origin = f"{caller_source}; patch files use their after bytes"
    src = root / "src"
    patched = set(record["files"])
    unresolved, truncated, omitted = [], [], []
    submodules = {}  # label -> alias, for a whole submodule named by `from . import sub`
    ordered = []  # imported definitions, (label, path, text), before the total cap
    callers = []  # changed-definition call sites: the reviewer's cheapest must-have, budgeted first
    changed, removed = _definition_diff(record)
    wanted = set(changed)  # names a reduced definition must keep: changed here or imported by the patch

    # Patched files and the delivery scripts that apply them are both reviewed
    # bytes: an import either one makes must resolve, or the reviewer cannot judge.
    scripts = (record.get("delivery_plan") or {}).get("artifacts") or {}
    sources = [(name, values["after"]["bytes"]) for name, values in record["files"].items()
               if values["after"] and is_python(name)]
    sources += [(name, values["bytes"]) for name, values in scripts.items() if is_python(name)]
    for name, encoded in sources:
        try:
            pairs = _imported_names(name, decode_b64_text(encoded))
        except SyntaxError:
            unresolved.append(f"syntax:{name}")
            continue
        wanted.update(alias for _, alias in pairs)
        for module, alias in pairs:
            # A package name resolves under src/ and, for a module that lives outside it
            # (a tools/ or checks/ script imported by dotted name), against the repo root,
            # the same roots the caller corpus below reads. Before this, such an import
            # resolved to nothing and was dropped silently: 76 of the 347 stored unknown
            # reviews (SITE_HOME/work/reviews) cite a tools module the reviewer never saw.
            path = _context_module_file(root, src, module)
            if path is not None and path.relative_to(root).as_posix() in patched:
                continue  # the reviewer already has this module's after bytes
            if path is None and "." not in module:
                continue  # a bare package (`from . import x`) has no module file here
            found = _resolve_export(root, src, module, alias, patched)
            if found is not None:
                ordered.append((f"{module}:{alias}", found[0], found[1]))
                continue
            # `from . import sub` names a submodule, not an export: include its
            # bytes instead of dropping it silently (the reviewer then lacks evidence).
            sub = _context_module_file(root, src, f"{module}.{alias}")
            if sub is None:
                unresolved.append(f"{module}:{alias}")
            elif sub.relative_to(root).as_posix() not in patched:
                ordered.append((f"{module}.{alias}", sub.relative_to(root).as_posix(),
                                sub.read_text(errors="replace")))
                submodules[f"{module}.{alias}"] = alias

    corpus = {}
    for base in (src, root / "checks", root / "tests", root / "tools"):
        if base.is_dir():
            for path in sorted(base.rglob("*.py")):
                rel = path.relative_to(root).as_posix()
                if rel not in patched:
                    corpus[rel] = path.read_text(errors="replace")
    # A patched module's own call sites are callers too: a changed helper used by
    # the function beside it (engine_router._eligible, 01764e6c) was never windowed
    # because the corpus skipped every patched file. Read them from their after bytes,
    # the same bytes the reviewer already receives.
    for rel in sorted(patched):
        values = record["files"][rel]
        if is_python(rel) and values.get("after"):
            corpus[rel] = decode_b64_text(values["after"]["bytes"])
    # A tools/ script imports its sibling modules by a bare `import map_tiles`
    # after a sys.path insert, so the module name carries no package prefix and
    # the attribute walk saw no caller. Name those modules from the corpus itself.
    corpus_modules = {Path(rel).stem for rel in corpus if "/" in rel}
    index = {}
    for rel, text in corpus.items():
        # Values are line sets here: _reference_index returns sorted lists, and a
        # patched file merges _own_references (a set) into the same names. A list
        # has no .update, so a name both imported and defined in one patched file
        # crashed the review (0f9a2c59, 2026-12-10).
        refs = {name: set(lines) for name, lines in _reference_index(text, changed, corpus_modules).items()}
        if rel in patched:
            # Inside the module that defines a name, a bare use is the reference.
            for name, lines in _own_references(text, changed).items():
                refs.setdefault(name, set()).update(lines)
        if refs:
            index[rel] = refs
    split = {}
    # Collect each symbol's own candidate windows (capped at CALLER_SITES) in a
    # deterministic file and line order, then share CALLER_TOTAL_SITES across
    # every symbol round-robin. Iterating sorted(changed) and spending the total
    # first-come let the alphabetically first broad names (GREEN, NOW, RED in
    # release 9a3d0425, 200 sites each) take all 600 windows and left 30 other
    # changed symbols, including the behaviour the patch changed, with zero
    # caller windows while the request was still 318 KB under budget.
    candidates, sites_by_symbol = {}, {}
    for symbol in sorted(changed):
        windows, sites = [], 0
        for rel, refs in index.items():
            hits = refs.get(symbol)
            if not hits:
                continue
            lines = split.get(rel)
            if lines is None:
                lines = split[rel] = split_lines(corpus[rel])
            ordered_hits = sorted(hits)
            sites += len(ordered_hits)
            for line in ordered_hits:
                if len(windows) >= CALLER_SITES:
                    break
                low, high = max(0, line - CALLER_RADIUS), line + CALLER_RADIUS + 1
                windows.append(f"{rel}:{line + 1}\n" + "\n".join(lines[low:high]))
        candidates[symbol] = windows
        sites_by_symbol[symbol] = sites
    chosen = {symbol: [] for symbol in candidates}
    active = [symbol for symbol in sorted(candidates) if candidates[symbol]]
    windowed = 0
    while active and windowed < CALLER_TOTAL_SITES:
        still = []
        for symbol in active:
            if windowed < CALLER_TOTAL_SITES:
                chosen[symbol].append(candidates[symbol][len(chosen[symbol])])
                windowed += 1
            if len(chosen[symbol]) < len(candidates[symbol]):
                still.append(symbol)
        active = still
    for symbol in sorted(changed):
        windows, sites = chosen[symbol], sites_by_symbol[symbol]
        if windows:
            callers.append((f"callers:{symbol}", caller_source, "\n---\n".join(windows)))
        if sites > len(windows):
            # Also when the total cap left zero windows: `sites > 0` is the fact
            # that matters, and a silent symbol would let context_complete read
            # true with its caller evidence missing (review of cad4feedb).
            truncated.append(f"callers:{symbol}")
        elif symbol in removed:
            # A removed name with no surviving reference is evidence, not silence:
            # say the search ran so the reviewer does not assume unseen callers.
            callers.append((f"callers:{symbol}", caller_source,
                            "no imported, attribute or named reference found in src/, checks/, tests/ or tools/"))

    cut_bytes, reduced = {}, []
    for label, path, text in ordered:
        # A whole submodule the patch does not change keeps only the statements that name
        # what the patch reads through it (`alias.attr`). Common import names (json, Path)
        # and other modules' changed names must not pull in every function of a 400 KB module.
        scope = wanted
        if label in submodules:
            scope = _attribute_uses(sources, submodules[label])
        text, _kept, cut, hard = _reduce_definition(text, scope)
        if hard:
            truncated.append(label)
        cut_bytes[label] = cut
        reduced.append((label, path, text))
    recovery, recovery_unresolved = recovery_context(root, record, patched)
    unresolved.extend(recovery_unresolved)
    modules, total, seen, budget = {}, 0, set(), {}
    for label, path, text in recovery + callers + reduced:
        # A name imported by several patched files is one excerpt: charge the
        # budget once, or duplicates crowd out distinct context.
        if label in seen:
            continue
        seen.add(label)
        if len(text) > CONTEXT_EXCERPT_BYTES:
            text = text[:CONTEXT_EXCERPT_BYTES]
            truncated.append(label)
        if total + len(text) > context_total_bytes():
            omitted.append(label)
            continue
        total += len(text)
        modules[label] = {"path": path, "text": text}
        budget[label] = {"kept_bytes": len(text.encode()), "cut_bytes": cut_bytes.get(label, 0)}
    return {"modules": modules, "truncated": sorted(set(truncated)),
            "omitted_over_limit": sorted(set(omitted)), "unresolved": sorted(set(unresolved)),
            "budget": budget, "source": origin}


RECOVERY_MODULE_LIMIT = 4
"""Changed entries one review spends on the modules its recovery argv names (probe, revert)."""


def _recovery_module_names(record):
    """Dotted modules the record's observation and revert argv run.

    ``-m NAME`` names a module; ``-c CODE`` runs code inline, so its imports are
    read from the source text instead. Only the commands the record actually
    retained are read: an empty argv names nothing. The ordinary path nests
    the argv under ``recovery`` (``observation_argv``/``revert_argv``, built by
    ``release_promotion.review``); a bare patch record carries them top-level
    as ``observe_argv``/``revert_argv``. Read both shapes: reading only the
    top-level names returned just the ``mishe_tauftauf`` package init for every
    ordinary release, so ``pin_observation`` never reached the reviewer and
    clean patches came back ``unknown`` for a recovery path that was supplied
    as evidence but never as source (7062895c, 2026-12-12).
    """
    nested = record.get("recovery") if isinstance(record.get("recovery"), dict) else {}
    sources = (
        (nested.get("observation_argv"), nested.get("revert_argv")),
        (record.get("observe_argv"), record.get("revert_argv")),
    )
    names = []
    for pair in sources:
        for argv in pair:
            if not isinstance(argv, (list, tuple)):
                continue
            argv = [str(a) for a in argv]
            for index, arg in enumerate(argv[:-1]):
                if arg == "-m":
                    names.append(argv[index + 1])
                elif arg == "-c":
                    names.extend(inline_mishe_imports(argv[index + 1]))
    return list(dict.fromkeys(names))


def recovery_context(root, record, patched):
    """The modules a release's retained recovery commands run, as review entries.

    The recovery evidence names the observation argv and the revert argv, but a
    reviewer cannot check a claim about code it is never shown: of 178 retained
    unknown verdicts, 81 say the recovery path cannot be verified, and 158 of
    the 159 owed ordinary releases observed with ``python -m
    mishe_tauftauf.pin_observation``, whose drain and arm logic is nowhere in
    the request. Each named module is included whole when the tree has it (a
    caller window would hide exactly the branches the reviewer needs); a
    module the tree lacks is returned as unresolved, never dropped silently.
    """
    found, unresolved = [], []
    for dotted in _recovery_module_names(record)[:RECOVERY_MODULE_LIMIT]:
        path = _context_module_file(root, root / "src", dotted)
        if path is None:
            unresolved.append(f"recovery:{dotted}")
            continue
        rel = path.relative_to(root).as_posix()
        if rel in patched or any(rel == entry[1] for entry in found):
            continue
        found.append((f"recovery:{dotted}", rel, path.read_text(errors="replace")))
    return found, unresolved


_PRE_ACTIVATION_QUESTION = (
    "This is a pre-activation review of code, deterministic tests and the executable "
    "delivery/recovery plan. Live activation and recovery results are not yet expected: "
    "apply runs only after this review passes, and verify independently exercises "
    "revert/reapply before delivery_verified can become true. Assess whether the supplied "
    "plan can safely produce that evidence; do not treat this review as verified delivery. "
    "Do the supplied patch bytes and test result support this bounded change under its "
    "stated cooperating-writer scope? Check code correctness, visible failures and scoped "
    "runtime recovery. Activation commands are required to restart consumers without "
    "editing source or performing irreversible external actions; arbitrary shell side "
    "effects and hostile concurrent writers are outside this scope. Do not require "
    "task/receipt/branch machinery or whole-system transactions. Suspicious for a concrete "
    "code defect under these preconditions; unknown for missing essential evidence.")

#: An ordinary release is already delivered when it is reviewed; asking for a
#: pre-activation plan it does not carry made reviewers answer ``unknown`` for clean
#: patches (measured on ``8ad57e3f`` and ``ac94997b``, 2026-11-15). For that path the
#: question names the retained recovery evidence instead of a plan that never exists.
_POST_DELIVERY_QUESTION = (
    "This is an asynchronous post-delivery review of an already-activated ordinary scoped "
    "release. Live activation already ran and required a passing functional observation, "
    "rolling back automatically on failure; the retained release evidence in context is "
    "the recovery path, not a plan to be applied. Assess whether the supplied patch bytes, "
    "test result and retained recovery evidence support this bounded change under its "
    "stated cooperating-writer scope; do not treat this review as verified delivery. Check "
    "code correctness, visible failures and scoped runtime recovery. Recovery commands are "
    "required to restore consumers without editing source or performing irreversible "
    "external actions; arbitrary shell side effects and hostile concurrent writers are "
    "outside this scope. Do not require task/receipt/branch machinery or whole-system "
    "transactions. Suspicious for a concrete code defect under these preconditions; unknown "
    "for missing essential evidence.")


def review_question(record):
    """The question for the review path the record belongs to.

    The pre-activation gate (``check`` then ``review`` before ``apply``) asks
    whether a delivery/recovery plan can produce its evidence. The ordinary async
    review examines an already-delivered release, whose recovery is retained
    evidence rather than a plan to run; ``release_promotion`` marks that path with
    ``review_kind = "ordinary-post-delivery"``.
    """
    return _POST_DELIVERY_QUESTION if record.get("review_kind") == "ordinary-post-delivery" else _PRE_ACTIVATION_QUESTION


def _reviewable_text(entry):
    """The reviewer's text for one manifest entry: UTF-8 text, or a marker for binary.

    A release that carries an image (docs/screens/*.png) used to fail the whole
    review as ``'utf-8' codec can't decode byte 0x89`` (f6cfe81a, 2026-11-26).
    A binary entry keeps its size and sha256 so the reviewer still sees it changed.
    """
    if not entry:
        return ""
    return reviewable_text(base64.b64decode(entry["bytes"]))

def shrink_to_turn_limit(request: dict, limit: int) -> dict | None:
    """Drop optional context until the request fits a CLI turn limit.

    Shared by the codex fallback (``wall_review.codex_fallback``), which must
    shrink an over-limit request before sending it, and ``review``, which
    re-validates the answer against the same deterministic shrink: the fallback
    recomputes ``input_hash`` over the shrunk patch, so validating only against
    the original request rejected every shrunk answer as a hash mismatch
    (measured 2026-12-13: releases fad59b7cd and 4c9a5c543 failed that way while
    the claude reader was weekly-limited).

    Pop ``context_modules.modules`` entries (least-recent first), naming each
    in ``omitted_over_limit``, and mark ``context_complete`` false. Then drop
    the described-path entries: unchanged files the builder handed over only
    so a page's rules could be traced to code they do not change, named by
    path in ``omitted_over_limit``. Then blank ``after_text`` on changed
    files that carry a ``source_diff``: that text duplicates the diff's new
    bytes (``review`` sends it whole only for small files, whose
    same-file helpers a hunk cannot show), so over the turn limit it is
    optional duplication, named in ``omitted_over_limit`` as
    ``after_text:<path>``. Measured 2026-12-12 on release 0f3bf3732: the
    floor after modules+described was 1,360,678 chars, of which changed
    ``after_text`` was 1,056,248 against 108,597 of diffs — blanking it
    reaches the reader instead of failing closed with nothing left to drop.
    Re-measured 2026-12-19 on stored request field-review-request-7292
    (605,338 chars, 8 changed files with both texts): the diff's context and
    ``+`` lines cover 25,065 of 200,340 after_text chars, so most of it is
    the untouched rest of each file, not duplication. The order is still
    right because that rest is optional (the diff carries every changed
    line) and is restored first: modules and described paths go before the
    mandatory diffs.
    Unchanged entries stay whole (their ``after_text`` is their only text).
    """
    import copy
    shrunk = copy.deepcopy(request)
    patch = shrunk.get("context", {}).get("patch")
    if not isinstance(patch, dict):
        return None
    modules = patch.get("context_modules")
    if not isinstance(modules, dict) or not isinstance(modules.get("modules"), dict):
        return None
    omitted = modules.setdefault("omitted_over_limit", [])
    budget = modules.get("budget")

    def fits():
        # The hash must describe the request exactly as returned: sort the
        # omission list first, since sorting it after hashing left the hash
        # naming a different order than the patch the fallback sent (review
        # finding on release c17ffdbcb).
        modules["omitted_over_limit"] = sorted(set(omitted))
        shrunk["context"]["context_complete"] = False
        shrunk["input_hash"] = hashlib.sha256(json.dumps(patch, sort_keys=True).encode()).hexdigest()
        return len(json.dumps(shrunk, ensure_ascii=False, allow_nan=False)) <= limit

    while modules["modules"]:
        label, _ = modules["modules"].popitem()
        if isinstance(budget, dict):
            budget.pop(label, None)
        omitted.append(label)
        if fits():
            return shrunk
    files = patch.get("files")
    if isinstance(files, dict):
        # A described path is an unchanged entry: before, runtime_before and
        # after are the same bytes, so its source_diff is empty. A mode-only
        # change has the same empty diff but different modes, which is
        # mandatory evidence: keep it (review finding on release c17ffdbcb).
        def described(entry):
            if not isinstance(entry, dict) or entry.get("source_diff"):
                return False
            modes = entry.get("modes")
            return not (isinstance(modes, dict) and len(set(modes.values())) > 1)

        for path in sorted(name for name, entry in files.items() if described(entry)):
            del files[path]
            omitted.append(path)
            if fits():
                return shrunk
        # Changed entries that also carry their after-text whole (small
        # files, see review): blank the duplicate largest first.
        # The diff stays; the omission is named so the reader knows a
        # same-file helper may be missing.
        changed = [(len(entry.get("after_text") or ""), path) for path, entry in files.items()
                   if isinstance(entry, dict) and entry.get("source_diff") and entry.get("after_text")]
        for _size, path in sorted(changed, reverse=True):
            files[path]["after_text"] = ""
            omitted.append(f"after_text:{path}")
            if fits():
                return shrunk
    return None



def _bounded_review_request(evidence, question, *, described_paths=()):
    """Build one complete request, dropping only low-priority context if needed.

    Drop unchanged files referenced by docs before symbol excerpts.
    ``symbol_context`` inserts changed-definition callers before imported
    definitions, so popping from the end keeps callers longer. Then blank the
    full after-text on changed files that already carry their diff: it
    duplicates the diff's new bytes, and on release 75eb9f4a 43 of 51 changed
    files added 1,400,839 bytes of it, pushing the request past the budget with
    no optional context left, while the diffs themselves were 126 KB (see the
    comment at ``MAX_CHANGED_AFTER_TEXT_BYTES``). Every omission is
    named and makes ``context_complete`` false.
    """
    reference = "exact scoped patch bytes and test result"

    def encode():
        body = json.dumps(evidence, sort_keys=True)
        context = evidence["context_modules"]
        complete = not (context["omitted_over_limit"] or context["truncated"] or context["unresolved"])
        request = {"version": 1, "input_hash": hashlib.sha256(body.encode()).hexdigest(),
                   "body": "Review the complete scoped patch and test evidence supplied in context.",
                   "questions": [{"id": "PATCH", "question": question}],
                   "context": {"context_complete": complete,
                               "evidence_references": [reference], "patch": evidence}}
        return request, json.dumps(request).encode()

    request, encoded = encode()
    context = evidence["context_modules"]
    for path in reversed(described_paths):
        if len(encoded) <= MAX_REVIEW_REQUEST_BYTES:
            break
        del evidence["files"][path]
        context["omitted_over_limit"].append(path)
        request, encoded = encode()
    while len(encoded) > MAX_REVIEW_REQUEST_BYTES and context["modules"]:
        label, _ = context["modules"].popitem()
        context.get("budget", {}).pop(label, None)
        context["omitted_over_limit"].append(label)
        request, encoded = encode()
    changed = [(len(entry.get("after_text") or ""), path) for path, entry in evidence["files"].items()
               if isinstance(entry, dict) and entry.get("source_diff") and entry.get("after_text")]
    for _size, path in sorted(changed, reverse=True):
        if len(encoded) <= MAX_REVIEW_REQUEST_BYTES:
            break
        evidence["files"][path]["after_text"] = ""
        context["omitted_over_limit"].append(f"after_text:{path}")
        request, encoded = encode()
    if len(encoded) > MAX_REVIEW_REQUEST_BYTES:
        raise ValueError(
            f"complete review request exceeds {MAX_REVIEW_REQUEST_BYTES}-byte budget "
            "after optional context removal; split the release")
    context["omitted_over_limit"] = sorted(set(context["omitted_over_limit"]))
    return encode()


def review(home, record):
    from .codex_review import validate_response
    config_path = home / "patch-review.json"
    config = json.loads((config_path if config_path.exists() else home / "publication-check.json").read_text())
    context = symbol_context(home, record)
    evidence = {"runtime": record["runtime"], "phase": record["phase"], "test": record["test"],
                "test_output": Path(record["test"]["log"]).read_text(), "files": {},
                "context_modules": context}

    for name, values in record["files"].items():
        texts = {key: _reviewable_text(values[key]) for key in ("before", "after", "runtime_before")}
        source_diff = "".join(difflib.unified_diff(
            texts["before"].splitlines(True), texts["after"].splitlines(True),
            fromfile=name+" before", tofile=name+" after"))
        # Full after-text only when there is no diff: an unchanged dependency has an
        # empty diff, so without this the reviewer sees only its hash. For a changed
        # file the diff already carries the new bytes, and sending both repeated
        # 937 KB of after-text next to an 86 KB diff in the 1d2f45b9 review.
        # A changed file keeps its full after-text when it is small: a hunk that calls
        # a same-file helper (engine_router 4fa-era paced route) was otherwise judged
        # `unknown` for missing PACE_MIN_WINDOW_MS/_is_num (01764e6c, 2026-12-08).
        after_text = texts["after"] if not source_diff or len(texts["after"]) <= MAX_CHANGED_AFTER_TEXT_BYTES else ""
        changes = {"after_text": after_text,
                   "modes": {key: values[key]["mode"] if values[key] else None for key in texts},
                   "hashes": {key: hashlib.sha256(text.encode()).hexdigest() for key, text in texts.items()},
                   "source_diff": source_diff}
        # Omit runtime_diff when the running tree is the source tree: the diff would
        # be byte-identical to source_diff, and the old "same as source_diff" marker
        # was not a diff a reviewer could apply to a hunk.
        if values["runtime_before"] != values["before"]:
            changes["runtime_diff"] = "".join(
                difflib.unified_diff(texts["runtime_before"].splitlines(True), texts["after"].splitlines(True), fromfile=name+" running before", tofile=name+" after"))
        evidence["files"][name] = changes
    evidence["gate_source"] = Path(__file__).read_text()
    if "recovery" in record:
        evidence["recovery"] = record["recovery"]
    if "delivery_plan" in record:
        plan = record["delivery_plan"]
        evidence["delivery_plan"] = {key: value for key, value in plan.items() if key != "artifacts"}
        evidence["delivery_scripts"] = {name: _reviewable_text(value)
                                        for name, value in plan["artifacts"].items()}
    # Bacchelli §VI.B: rationale ("what changed and why") determines reviewer
    # understanding; include it when present so the understanding gate can
    # distinguish low-context from well-described patches.
    for field in ("description", "rationale"):
        value = record.get(field)
        if isinstance(value, str) and value and not value.isspace():
            evidence["rationale"] = value
            break
    request, encoded = _bounded_review_request(
        evidence, review_question(record), described_paths=record.get("described_paths", ()))
    # The outer budget must exceed the reviewer's own model-call budget, or the
    # gate kills a reviewer that would have finished and reports a false refusal.
    outer = _worker_timeout(config)
    result = decode_review_response(_worker(config["command"], encoded, outer))
    # The codex fallback shrinks an over-limit request and recomputes
    # ``input_hash`` over the shrunk patch, so its answer names the shrunk hash.
    # Accept exactly that deterministic shrink of this request, never any other
    # hash: a fallback that dropped context must not lose its answer here, and a
    # fabricated answer must still be refused.
    answered = request
    if result.get("input_hash") != request["input_hash"]:
        from .codex_review import MAX_INPUT_CHARS
        shrunk = shrink_to_turn_limit(request, MAX_INPUT_CHARS) if len(encoded) > MAX_INPUT_CHARS else None
        if shrunk is None or result.get("input_hash") != shrunk["input_hash"]:
            validate_response(request, result)
        validate_response(shrunk, result)
        answered = shrunk
    else:
        validate_response(request, result)
    return {"clear": result["results"][0].get("verdict") == "clear", "request_hash": answered["input_hash"], "response": result}


def check(home, identity, command, *, activate=None, observe=None, revert_observe=None, revert=None, description=None):
    from .delivery_requests import check_admission
    with lock(home):
        check_admission(home)
        record = status(home, identity)
        # The reviewer judges intent from this field; without it an unknown
        # verdict on the same bytes is the only possible answer.
        if description:
            record["description"] = description
        # A check produces no delivery verdict of its own: leave the field unset
        # so an aborted attempt is not read as a genuine non-delivery. _apply and
        # _revert write False only once bytes actually move.
        record.pop("delivery_verified", None)
        record.pop("verification", None)
        # A fresh check supersedes an earlier failure; otherwise a review- or
        # test-unavailable attempt leaves `failure` set and a later successful
        # check renders a false failure for a healthy patch.
        record.pop("failure", None)
        if activate is not None or observe is not None or revert_observe is not None:
            if not activate or not observe or not revert_observe:
                raise ValueError("check requires activate, observe and revert-observe together")
            # Without an explicit revert the revert re-runs the new activation and
            # re-pins the new code (a5dca7c3: "activated 38e28e3d" in its revert log).
            if revert is None:
                raise ValueError("check requires an explicit revert argv; a missing one re-runs activate")
            record["delivery_plan"] = delivery_plan(home, activate, observe, revert_observe, revert=revert)
            # An unresolvable command is refused before tests or review are spent on it.
            preflight(home, record["delivery_plan"])
        else:
            record.pop("delivery_plan", None)
        for name, values in record["files"].items():
            values["after"] = snapshot(target(home.parent, name))
        changed_in_check_tree = []
        try:
            with _check_tree(home, record["files"]) as check_tree:
                test_command = command_for_tree(command, home.parent, check_tree)
                record["test"] = run(home, identity, "test", test_command,
                                     timeout=TEST_TIMEOUT_S, cwd=check_tree)
                record["test"]["command"] = command
                record["test"]["execution"] = "detached worktree with manifest after-bytes"
                changed_in_check_tree = [name for name, values in record["files"].items()
                                         if snapshot(target(check_tree, name)) != values["after"]]
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # A failed test must not keep a verdict from an earlier review of the
            # same record, or the phase falls while the dashboard still reads it.
            record.update(phase="test-unavailable", failure=str(exc))
            record.pop("review", None)
            _save(location(home, identity), record)
            raise
        if record["test"]["code"]:
            # A failing deterministic check invalidates any earlier verdict on this
            # record; leaving it renders a healthy review under a failed phase.
            record.update(phase="test-failed")
            record.pop("review", None)
            _save(location(home, identity), record)
            raise ValueError("deterministic patch check failed")
        changed = changed_in_check_tree + [name for name, values in record["files"].items()
                   if tree_drifted(home.parent, name, values["after"])]
        if changed:
            # Bytes changed under the check; any earlier verdict was on those bytes.
            # Name the files: a bare phase cannot tell a peer's commit to a shared
            # checkout from a test that wrote to a tracked file, and that difference
            # picks the fix. Every sibling failure phase already records `failure`.
            record.update(phase="test-mutated-source",
                          failure="source changed during deterministic check: " + ", ".join(sorted(changed)))
            record.pop("review", None)
            _save(location(home, identity), record)
            raise ValueError("source changed during deterministic check; recheck exact bytes")
        # Delivery is automatic and never waits for a reviewer (operator policy 2026-11-14): the deterministic
        # check above is the gate. Review is asynchronous evidence after the pin moves; a defect it finds is a
        # new commit and another pin move.
        record.pop("review", None)
        record["phase"] = "tested"
        _save(location(home, identity), record)


def _revert(home, identity, record, activate, revert_argv=None):
    runtime = Path(record["runtime"])
    record["delivery_verified"] = False
    try:
        for name, values in record["files"].items():
            current = snapshot(target(runtime, name))
            if current not in (values["runtime_before"], values.get("after")):
                raise ValueError(f"runtime changed outside this patch: {name}; reconcile before revert")
        for name, values in record["files"].items():
            path = target(runtime, name)
            restore(path, values["runtime_before"], expected=snapshot(path))
        # The plan's revert argv restores the old pin; re-running the new
        # activation would re-pin the new code and call that a revert.
        revert_argv = revert_argv or (record.get("delivery_plan") or {}).get("revert") or activate
        record["revert_activation"] = run(home, identity, "revert", revert_argv)
        record["phase"] = "reverted" if record["revert_activation"]["code"] == 0 else "reverted-activation-failed"
        if record["revert_activation"]["code"]:
            raise ValueError("revert activation failed; scoped bytes restored but consumer state UNKNOWN")
        # A later successful revert supersedes an earlier failed one; leaving the
        # stale marker makes an applied, verified record (e.g. a final verify
        # revert) carry a failure that no longer applies.
        record.pop("rollback_failure", None)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record.update(phase="revert-failed", rollback_failure=str(exc))
        raise
    finally:
        _save(location(home, identity), record)


def revert(home, identity, activate):
    from .delivery_requests import check_admission
    refuse_inside_own_wake(home)
    with lock(home):
        check_admission(home)
        record = status(home, identity)
        plan = record.get("delivery_plan") or {}
        # Resolve the argv that restores the old pin before any runtime byte
        # moves. Re-running the new activation as the revert re-pins the new
        # code and calls it a revert (the a5dca7c3 failure); an empty argv
        # would move bytes and then fail in run(). Refuse both up front. A
        # legacy record without a plan is checked against the activation it
        # recorded.
        revert_argv = plan.get("revert") or activate
        reference = plan.get("activate", record.get("activate"))
        if not revert_argv or (not plan.get("revert") and revert_argv == reference):
            raise ValueError(f"{identity}: delivery plan has no revert argv; refusing to revert with no command or by re-activating")
        _revert(home, identity, record, activate, revert_argv=revert_argv)


def apply(home, identity, activate, observe):
    from .delivery_requests import check_admission
    refuse_inside_own_wake(home)
    check_admission(home)
    with lock(home):
        check_admission(home)
        record = status(home, identity)
        _apply(home, identity, record, activate, observe)


def _apply(home, identity, record, activate, observe):
    if record["phase"] not in ("tested", "reviewed"):
        raise ValueError("patch needs a passing deterministic check")
    runtime = Path(record["runtime"])
    for name, values in record["files"].items():
        if tree_drifted(home.parent, name, values["after"]):
            raise ValueError(f"patch changed since review: {name}")
        if snapshot(target(runtime, name)) != values["runtime_before"]:
            raise ValueError(f"runtime changed since prepare: {name}")
    # Historical callers supplied commands at apply time. Independently review
    # that plan before any runtime writes; it cannot certify exercised recovery.
    if "delivery_plan" not in record:
        record["delivery_plan"] = delivery_plan(home, activate, observe)
        try:
            record["review"] = review(home, record)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            # Same hazard as check(): a flake here must not leave the verdict of an
            # earlier review, which certified different evidence, under a failed phase.
            record.update(phase="review-unavailable", failure=str(exc))
            record.pop("review", None)
            _save(location(home, identity), record)
            raise
        if not record["review"]["clear"]:
            record["phase"] = "review-refused"
            _save(location(home, identity), record)
            raise ValueError("delivery plan review refused; see saved response")
    validate_plan(home, record, activate, observe)
    record.update(phase="applying", activate=activate, observe=observe, delivery_verified=False)
    _save(location(home, identity), record)
    try:
        for name, values in record["files"].items():
            restore(target(runtime, name), values["after"], expected=values["runtime_before"])
        record["activation"] = run(home, identity, "activate", activate)
        record["observation"] = run(home, identity, "observe", observe, timeout=OBSERVE_TIMEOUT_S)
        if record["activation"]["code"] or record["observation"]["code"]:
            raise ValueError("live patch activation/observation failed")
        for name, values in record["files"].items():
            if snapshot(target(runtime, name)) != values["after"]:
                raise ValueError(f"runtime changed during live observation: {name}")
        validate_plan(home, record, activate, observe)
        record.update(phase="applied", applied_at=datetime.now(timezone.utc).isoformat())
        _save(location(home, identity), record)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        record["failure"] = record["apply_failure"] = str(exc)
        _revert(home, identity, record, activate)
        raise


def verify(home, identity):
    """Exercise revert, observe the old consumer, reapply, and observe the new one."""
    from .delivery_requests import check_admission
    # Before any runtime write: refusing after _revert would leave the old bytes in place.
    refuse_inside_own_wake(home)
    check_admission(home)
    with lock(home):
        check_admission(home)
        record = status(home, identity)
        plan = record.get("delivery_plan", {})
        if record["phase"] != "applied" or not plan.get("revert_observe"):
            raise ValueError("verification needs applied bytes and a reviewed revert-observe plan")
        # Same refusal as revert(): with no revert argv, _revert would re-run the
        # new activation and re-pin the new code (a5dca7c3 verify failure).
        if not plan.get("revert"):
            raise ValueError("verification needs an explicit revert argv; a missing one re-runs activate")
        validate_plan(home, record, plan["activate"], plan["observe"])
        for name, values in record["files"].items():
            if snapshot(target(Path(record["runtime"]), name)) != values["after"]:
                raise ValueError(f"runtime changed before verification: {name}")
        _revert(home, identity, record, plan["activate"])
        restored_consumer_observed = False
        try:
            record["revert_observation"] = run(home, identity, "revert-observe", plan["revert_observe"], timeout=OBSERVE_TIMEOUT_S)
            if record["revert_observation"]["code"]:
                raise ValueError("revert observation failed; delivery remains incomplete")
            restored_consumer_observed = True
            record["phase"] = "reviewed"
            _save(location(home, identity), record)
            _apply(home, identity, record, plan["activate"], plan["observe"])
            # A successful exercise supersedes an earlier failed apply: leaving
            # its failure strings would render a verified patch as still broken
            # (wall_view prints record["failure"] for any record that has it).
            record.pop("apply_failure", None)
            record.pop("failure", None)
            record["verification"] = {"at": datetime.now(timezone.utc).isoformat(),
                                      "patch_hash": patch_hash(record),
                                      "plan_hash": hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()}
            record["delivery_verified"] = True
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if record["phase"] == "reverted" and not restored_consumer_observed:
                record["phase"] = "revert-observation-failed"
            record["verification_failure"] = str(exc)
            raise
        finally:
            _save(location(home, identity), record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("action", choices=["prepare", "check", "apply", "revert", "verify", "status"])
    parser.add_argument("--files", nargs="+")
    parser.add_argument("--base", help="git ref whose committed bytes are the patch's before (for a change already committed)")
    parser.add_argument("--command", help="JSON argument list for deterministic check")
    parser.add_argument("--activate", help="JSON argument list restarting affected consumers")
    parser.add_argument("--observe", help="JSON argument list checking real live consumers")
    parser.add_argument("--revert-observe", help="JSON argument list checking the restored live consumer")
    parser.add_argument("--revert", help="JSON argument list restoring the old consumer pin")
    parser.add_argument("--description", help="what changed and why, shown to the strong reviewer")
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.home, args.id, args.files or [], base=args.base)
    elif args.action == "check":
        check(args.home, args.id, decode_argv(args.command),
              activate=decode_argv(args.activate),
              observe=decode_argv(args.observe),
              revert_observe=decode_argv(args.revert_observe),
              revert=decode_argv(args.revert), description=args.description)
    elif args.action == "apply":
        apply(args.home, args.id, decode_argv(args.activate), decode_argv(args.observe))
    elif args.action == "revert":
        revert(args.home, args.id, decode_argv(args.activate))
    elif args.action == "verify":
        verify(args.home, args.id)
    print(json.dumps(status(args.home, args.id), indent=2))


if __name__ == "__main__":
    main()

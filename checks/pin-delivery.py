#!/usr/bin/env python3
"""Detector: the outcome of the newest pin promotion (``mishe release advance``), as a signal.

Reads the newest record under SITE/work/releases (written by release_promotion.promote) and the live pointer.

  GREEN    runtime/current has its runtime package, and either it names the delivered release
           or a promotion is still running and younger than --stuck-min
  RED      the current release has no runtime package or no __main__.py entry point, the newest promotion ended in
           check-failed, check-mutated-*, rolled-back or UNKNOWN with its recorded cause, or a RUNNING record
           past --stuck-min whose process is gone (a dead run: the phase was never rewritten when it died)
  UNKNOWN  no promotion record, an unreadable or unorderable record, an unusable or mismatched pointer,
           or a promotion still running past --stuck-min (or its liveness untellable there).

A GREEN reading is also this check's own observation of the ``moving-pin-delivery`` latch: that
signal is published only when a promotion runs, so a pin equal to HEAD leaves it ``VERIFIED`` and
unobserved until the generic expiry sweep turns it UNKNOWN after its 7200s ``max_age`` — a wake for
field-review with nothing to review (2026-11-17, a 2h-quiet window after ``fc834468``). Re-observing
the record's own outcome here (same value and event, so no edge and no wake; a swept-UNKNOWN reading
is restored) keeps the latch as fresh as this reading, while a stall still leaves the pin trailing
HEAD, which ``pin-lag`` reports.

Exit: 0 GREEN, 2 RED, 3 UNKNOWN. GREEN prints to stdout, the others to stderr.
"""
import argparse
import ast
import builtins
import json
import sys
import time
from pathlib import Path

FAILED = {"check-failed", "check-mutated-source", "check-mutated-command", "delivery-busy", "rolled-back", "UNKNOWN"}
# delivery-busy is written only as the promote gives up (held_delivery_lock raised), so it is a dead
# run, not a live one: counting it as running reported GREEN for a delivery that never started.
RUNNING = {"checking", "waiting-for-wakes", "activating"}

def promote_is_live(record):
    """Canonical liveness via pin-lag (record owner), loaded lazily only past the stuck bound."""
    import importlib.util
    path = Path(__file__).resolve().parent / "pin-lag.py"
    spec = importlib.util.spec_from_file_location("pin_lag_for_pin_delivery", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.promote_is_live(record)


def newest(directory):
    """Return the newest orderable promotion and evidence of any unreadable record.

    A file with no usable creation time could describe the latest promotion.
    The caller reports UNKNOWN even when an orderable record matches the pin.

    ``work/releases`` also holds records that are not promotions: a
    ``review-observation`` (a reviewer's finding on one release) carries its own
    ``recorded_at``/``observed_at`` and no ``created_at``, so reading it as a torn
    promotion made pin-delivery UNKNOWN for a healthy pin (2026-12-10, record
    mishe-release-review-observation-2aec3e84b101.json). A record that declares a
    non-promotion ``kind`` is skipped by what it says it is, never by what it
    lacks: a promotion record with no usable creation time still makes the
    newest promotion UNKNOWN.
    """
    best = None
    unreadable = None
    for path in directory.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(record, dict):
                raise ValueError("expected a JSON object")
            kind = record.get("kind")
            if isinstance(kind, str) and kind and kind != "promotion":
                continue
            created_at = record.get("created_at")
            if (type(created_at) not in (int, float)
                    or not -sys.float_info.max <= created_at <= sys.float_info.max):
                raise ValueError("created_at must be a finite numeric timestamp")
        except (OSError, ValueError) as error:
            unreadable = (path, error)
            continue
        if best is None or created_at > best["created_at"]:
            best = record
    return best, unreadable


def delivered_record_naming(directory, sha):
    """A delivered promotion record for ``sha``, or None.

    Concurrent promotions are created seconds apart, so ``newest`` by
    ``created_at`` can pick a still-waiting retry over the promotion that
    actually delivered and moved the pin (2026-12-14: a96c771c created
    07:47:52, delivered 08:17:22; the ca31eafa retry created 07:48:12 was
    still waiting-for-wakes, and its process was dead once the pin moved
    past it). The pin itself names which delivery is live, so a delivered
    record matching it outranks a created-later RUNNING orphan.
    """
    for path in directory.glob("*.json"):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        kind = record.get("kind")
        if isinstance(kind, str) and kind and kind != "promotion":
            continue
        if record.get("phase") == "delivered" and record.get("sha") == sha:
            return record
    return None


def pointer_target(home):
    link = home / "runtime" / "current"
    if not link.is_symlink():
        raise OSError("expected a symlink")
    target = link.resolve(strict=True)
    if not target.is_dir():
        raise NotADirectoryError(f"target is not a directory: {target}")
    return target


SRC = Path(__file__).resolve().parents[1] / "src"
"""The release's own ``src``: the promotion's observation runtime, as its unit pins PYTHONPATH."""


def keep_outcome_current(home, record, now):
    """Re-observe the newest promotion's delivered outcome as ``moving-pin-delivery``.

    The same value and event are not an edge, so a healthy latch only has its freshness stamp
    advanced and no subscriber is woken; a reading the expiry sweep turned UNKNOWN is restored
    to the outcome the record still shows. A latch the promotion never published is left to its
    never-observed grace: nothing here may stand in for the missing publisher. This check's own
    signal must not fail because the latch could not be re-observed, so the reason goes to stderr
    and the caller's reading stands.
    """
    try:
        if str(SRC) not in sys.path:
            sys.path.insert(0, str(SRC))
        from mishe_tauftauf import signal_store
        if signal_store.recorded(home, "moving-pin-delivery") is None:
            return
        signal_store.observe(home, "moving-pin-delivery", "VERIFIED", now=now, source="pin-delivery",
                             event=f"{record.get('sha', '')}:delivered")
    except (ImportError, OSError, ValueError) as exc:
        print(f"pin-delivery: could not record the moving-pin-delivery outcome "
              f"({type(exc).__name__}: {exc}); its reading stands and may age to UNKNOWN", file=sys.stderr)


def runs_something(entry):
    """True when the entry point calls something; an import, a comment or a docstring alone dispatches nothing.

    A comment-only __main__.py is non-blank text, so a whitespace test read it GREEN while
    ``python -m`` exits 0 without an outcome (field-review artifact, 2026-11-22, b29695d7).
    An import-only __main__.py (``from .cli import main``) passed a bare "has a statement" test
    for the same reason: python -m imports it and exits 0 with no checker outcome
    (field-review-pin-import-only-20261122). Requiring a call means the entry point dispatches
    a command. A syntax error cannot run either, so it is no entry point.
    """
    try:
        tree = ast.parse(entry.read_text(encoding="utf-8", errors="replace"), filename=str(entry))
    except SyntaxError:
        return False
    bound = _module_bound_names(tree)
    return any(isinstance(node, ast.Call) and not _builtin_callee(node, bound) for node in _import_time_nodes(tree))


_LITERAL_ROOTS = (ast.Constant, ast.JoinedStr, ast.List, ast.Tuple, ast.Set, ast.Dict,
                  ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _module_bound_names(tree):
    """Collect possible builtin shadows from the same import-time walk used for calls.

    A name the module binds shadows a builtin of the same name: ``from .cli import help`` makes
    ``help()`` a dispatch, not the builtin (field review of b577ab92 found the builtin test read it as no dispatch).
    An assignment inside an uncalled function or an import under an inverted main guard cannot
    shadow a module-level builtin during startup.
    """
    bound = set()
    for node in _import_time_nodes(tree, module_scope=True):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            bound.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound.add(node.id)
    return bound


def _builtin_callee(call, bound=frozenset()):
    """True when a call runs no command dispatch: a builtin such as ``print`` or ``len``, or a method
    called on a literal such as ``''.join([])`` (its root is a value, not a launcher).

    An entry point whose only call is ``print("hi")`` or ``''.join([])`` ran nothing and read GREEN:
    the walker counted every call (measured 2026-11-23 on probe files; the real entry point calls a
    name imported from the package). A root name the module binds itself is not a builtin.
    """
    func = call.func
    while isinstance(func, ast.Attribute):
        func = func.value
    if isinstance(func, _LITERAL_ROOTS):
        return True
    return isinstance(func, ast.Name) and hasattr(builtins, func.id) and func.id not in bound \
        and func.id not in ("exit", "quit")


def _is_main_guard(test):
    """Truth of a test that is fixed by ``__name__ == "__main__"`` under ``python -m``; None for any other test.

    Covers ``__name__ == "__main__"``, its reversed form ``"__main__" == __name__``, the ``!=`` forms,
    and any ``not`` wrapped around them (field-review-pin-guard-20261123 found the reversed and negated
    shapes still counted as dispatches).
    """
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        inner = _is_main_guard(test.operand)
        return None if inner is None else not inner
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left, right = test.left, test.comparators[0]
        if isinstance(right, ast.Name) and right.id == "__name__" and isinstance(left, ast.Constant):
            left, right = right, left
        if (isinstance(left, ast.Name) and left.id == "__name__"
                and isinstance(right, ast.Constant) and right.value == "__main__"):
            if isinstance(test.ops[0], ast.Eq):
                return True
            if isinstance(test.ops[0], ast.NotEq):
                return False
    return None


_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)


def _import_time_nodes(tree, module_scope=False):
    """Nodes that run when ``python -m`` executes the module: a call inside an uncalled def or lambda
    dispatches nothing, and neither does a call under an ``if __name__ != "__main__"`` guard (the
    inverted guard read GREEN on 9189368a: field-review-pin-guard-20261123).

    With ``module_scope`` the walk also stops at class bodies and comprehensions: their names are
    not module-scope bindings, so they cannot shadow a builtin (c54cc3f3 review: ``class C: help = 1``
    made ``help("hi")`` a dispatch and read GREEN). Calls in those bodies still run at import."""
    pending = list(ast.iter_child_nodes(tree))
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if module_scope and (isinstance(node, ast.ClassDef) or isinstance(node, _COMPREHENSIONS)):
            continue
        if isinstance(node, ast.If):
            guard = _is_main_guard(node.test)
            if guard is False:
                pending.extend(node.orelse)
                continue
            if guard is True:
                pending.extend(node.body)
                continue
        pending.extend(ast.iter_child_nodes(node))


def last_failing_line(record):
    out = (record.get("check") or {}).get("output")
    if not isinstance(out, str):
        return ""
    lines = [line for line in out.splitlines() if line.strip()]
    if not lines:
        return ""
    diagnostic = [line for line in lines if line.startswith("FAILED") or "error" in line.lower()]
    return (diagnostic[-1] if diagnostic else lines[-1])[:240]

def delivery_breakdown(record):
    """Check/wait/activate minutes from a delivered record's own stamps, or "" for legacy records.

    Promotion time is the standing runtime question. The record already stamps each stage;
    showing them on the GREEN detail makes the breakdown readable from the signal every wake
    instead of a JSON dig (2026-11-20, 8592c07c: 8.6 min check, 14.5 min waiting for a running
    wake, 0.2 min activation).
    """
    parts = []
    for label, start, stop in (("check", record.get("created_at"), record.get("waiting_since")),
                               ("wait", record.get("waiting_since"), record.get("activation_started_at")),
                               ("activate", record.get("activation_started_at"), record.get("delivered_at"))):
        if isinstance(start, (int, float)) and isinstance(stop, (int, float)) and stop >= start:
            parts.append(f"{label} {(stop - start) / 60:.0f}m")
    return " (" + ", ".join(parts) + ")" if parts else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--stuck-min", type=float, default=60.0)
    ap.add_argument("--now", type=float, default=None)
    a = ap.parse_args(argv)
    now = time.time() if a.now is None else a.now
    record, unreadable = newest(a.home / "work" / "releases")
    if unreadable is not None:
        path, error = unreadable
        print(f"pin-delivery: the promotion record {path.name} could not be read "
              f"({type(error).__name__}: {error}); the newest promotion is "
              f"UNKNOWN, not the newest record that could be parsed", file=sys.stderr)
        return 3
    if record is None:
        print("pin-delivery: no promotion record yet; cannot tell", file=sys.stderr)
        return 3
    phase, sha = record.get("phase"), str(record.get("sha", ""))[:8]
    age_min = (now - record["created_at"]) / 60
    # A RUNNING phase is aged from its own start when the record stamps one: the check stage can
    # take 25 min and a healthy wait for the dispatch lock spans its quiet poll (120 s now,
    # 600 s in legacy records without quiet_poll_s) plus the activation hold, so created_at
    # reached --stuck-min 60 while a live promotion was still waiting for wakes that had to
    # yield first. The hold bound is the longest candidate wake ceiling in the route table
    # plus the quiet poll and the startup/teardown allowance (2520 s at the live 2100 s
    # candidate ceilings), so a wait is aged
    # against the bound the promotion actually used rather than a fixed minute count.
    since = record.get({"waiting-for-wakes": "waiting_since",
                        "activating": "activation_started_at"}.get(phase))
    phase_min = (now - since) / 60 if isinstance(since, (int, float)) else age_min
    stuck_min = a.stuck_min
    hold_s = record.get("activation_hold_s")
    # activation_hold_s already includes the quiet poll (activation_hold_s() in
    # release_promotion adds QUIET_POLL_S), so it is the bound the promotion used,
    # not a quantity to add the poll to again.
    if phase == "waiting-for-wakes" and isinstance(hold_s, (int, float)) and not isinstance(hold_s, bool):
        stuck_min = max(stuck_min, float(hold_s) / 60.0)
    if phase == "delivered" or phase in RUNNING:
        status = f"{sha} is recorded delivered" if phase == "delivered" else f"promotion of {sha} is {phase}"
        try:
            target = pointer_target(a.home)
            package = target / "src" / "mishe_tauftauf"
            package_present = (package / "__init__.py").is_file()
            # The pinned CLI starts as ``python -m mishe_tauftauf``: a release whose package imports
            # but lacks __main__.py cannot be run by its own entry point (2026-11-22 partial-loss counterexample).
            # An empty file is no entry point either: the retained trial of 3cb5fea3 ran an empty
            # __main__.py and the checker still read GREEN (field-review artifact, 2026-11-22).
            entry = package / "__main__.py"
            entry_present = entry.is_file() and runs_something(entry)
        except (OSError, RuntimeError) as exc:
            print(f"pin-delivery: {status} but runtime/current is unusable: {exc}", file=sys.stderr)
            return 3
        # While a promotion runs, the previous release or the candidate may be the live one.
        # point() changes runtime/current before activate() can persist activated=True. If that
        # process dies in the gap, the candidate is live but the record still looks in flight.
        # Do not call that GREEN: the pin moved, but the record never confirmed the transition.
        if (phase == "activating" and target.name == record.get("sha")
                and record.get("activated") is not True):
            # A promotion that dies between point() and the activated save leaves
            # exactly this shape (2026-12-15 f4a4e1f9: OOM storm, sync plant-lock
            # wait, exit 2). Young or live it stays UNKNOWN below; past the stuck
            # bound with no live process it is a dead run, so the dead-run RED
            # names it instead of UNKNOWN forever.
            if phase_min > stuck_min and promote_is_live(record) is False:
                print(f"pin-delivery: promoting {sha} flipped the pin but never confirmed "
                      f"activation and its process is gone ({phase_min:.0f} min): the record is a dead run",
                      file=sys.stderr)
                return 2
            print(f"pin-delivery: promotion of {sha} is activating and runtime/current names its candidate, "
                  "but the record does not confirm activation; outcome is UNKNOWN", file=sys.stderr)
            return 3
        # A running record whose pin is neither its candidate nor its previous release was
        # orphaned: a later promotion moved the pin past it (2026-12-10, record 2a85a8d1 stayed
        # "activating" for 30 min while runtime/current named 81cd7551). Newest-record GREEN is then false.
        previous = record.get("previous")
        if phase in RUNNING and isinstance(previous, str) and previous and target.name not in (record.get("sha"), previous):
            # A RUNNING orphan is superseded when the pin names a delivered record:
            # concurrent promotions created seconds apart leave the waiting retry
            # newest by created_at while the delivered one moved the pin (2026-12-14
            # ca31eafa/a96c771c). Judge by the delivered record the pin names; an
            # orphan with no delivered record naming the pin stays UNKNOWN below.
            delivered = delivered_record_naming(a.home / "work" / "releases", target.name)
            if delivered is None:
                print(f"pin-delivery: promotion of {sha} is {phase} but runtime/current names {target.name[:8]}, "
                      f"neither its candidate nor its previous release; the record is orphaned", file=sys.stderr)
                return 3
            record, phase, sha = delivered, "delivered", str(delivered.get("sha", ""))[:8]
            age_min = (now - record["created_at"]) / 60
            status = f"{sha} is recorded delivered"
        if phase == "delivered" and target.name != record.get("sha"):
            print(f"pin-delivery: {sha} is recorded delivered but runtime/current names {target.name[:8]}", file=sys.stderr)
            return 3
        if not package_present:
            print(f"pin-delivery: {status} but the runtime package is missing from {target}", file=sys.stderr)
            return 2
        if not entry_present:
            print(f"pin-delivery: {status} but the runtime entry point mishe_tauftauf/__main__.py is missing from {target}",
                  file=sys.stderr)
            return 2

    if phase == "delivered":
        # The pin moved when the record was marked delivered, not when its promotion
        # started: the promotion's own age read "delivered 32 min ago" for a pin that had
        # named the release for one minute (2026-11-18 05:52Z).
        done = record.get("delivered_at")
        live_min = (now - done) / 60 if isinstance(done, (int, float)) else age_min
        print(f"pin-delivery: GREEN {sha} delivered {live_min:.0f} min ago ({len(record.get('paths', []))} paths)"
              f"{delivery_breakdown(record)}")
        keep_outcome_current(a.home, record, now)
        return 0
    if phase in RUNNING:
        if phase_min > stuck_min:
            live = promote_is_live(record)
            if live is False:
                print(f"pin-delivery: promotion of {sha} has been {phase} for {phase_min:.0f} min but its process is not running: the record is a dead run, not a live promotion", file=sys.stderr)
                return 2
            if live is None:
                print(f"pin-delivery: promotion of {sha} has been {phase} for {phase_min:.0f} min and liveness cannot be told", file=sys.stderr)
                return 3
            print(f"pin-delivery: promotion of {sha} has been {phase} for {phase_min:.0f} min", file=sys.stderr)
            return 3
        print(f"pin-delivery: GREEN promotion of {sha} is {phase} ({phase_min:.0f} min)")
        return 0
    if phase in FAILED:
        print(f"pin-delivery: {sha} {phase} {age_min:.0f} min ago: {record.get('failure') or last_failing_line(record) or 'no reason recorded'}",
              file=sys.stderr)
        return 2
    print(f"pin-delivery: {sha} is in phase {phase!r}; cannot tell", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())

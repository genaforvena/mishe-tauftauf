"""The novice round: one weak model, the reader's book, a sandbox at the live pin, checked by the plant.

Why this exists (operator 2026-12-19): a deliberately naive user on a small model should get
newcomer tasks done from the README and ``docs/`` alone, using the ``mishe`` command, and every
place it got stuck should become a signal that makes Mishe more capable with less model.
Before this module the novice role was prose only: its pass tally lived on a wall and nothing
could go RED. Here a round is a record:

* the **task set** (``novice/set.json``) is versioned by a hash of its tasks, so a rate is
  only compared within one hash and a reworded task starts a new baseline;
* the **sandbox** is a clone of the live pin (``runtime/current``), so a failure is in the
  code the plant runs, not in an unpublished ``HEAD``;
* every step's ``expect`` runs against the sandbox's own files and the plant's own commands
  (``view``, ``signal show``, ``wall show``), so the score is not the model's self-report;
* findings are records with a status, so ``open -> sent -> fixed -> retested`` is followable
  and a fix that was never retested stays visible.

The model keeps only the residual judgement: it reads the round's brief (what it would have
typed, what the plant saw) and says which part of the book made it guess. Its one-line
findings are recorded by ``mishe novice finding``.

Verdicts (``checks/novice-unaided.py``, ``checks/novice-findings.py``) read only these
records. A missing record is UNKNOWN there, never a pass.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import novice_text
from .state_files import read_json_lines

ROLE = "novice"
WORKSPACE_DEFAULT = Path("/mnt/mishe-scratch/novice")
STATE = Path("novice")
SET_FILE = "set.json"
ROUNDS = "rounds.jsonl"
FINDINGS = "findings.jsonl"
RUNS = 2
MAX_AGE = 3 * 3600.0
"""How old the newest round may be before the score reads UNKNOWN (the duty's signal max_age)."""
RUN_TIMEOUT = 180.0
SANDBOX_BUILD_TIMEOUT = 420.0
"""Floor for the sandbox's rust build step. Round 128 (2027-01-01 12:26Z, pin 88f9b1771, the
first pin carrying mishe-records' serde dependency) built 8 of 9 crates before the round's 180 s
step timeout killed the ninth, under a host load average near 7; a rerun with the cache warmed
took another 130 s. The build is harness setup, not a newcomer task, so it gets its own floor
instead of being reported as a blocked sandbox on a pin that changes a Rust dependency."""
CHECK_BY_DAYS = 7
RETEST_GRACE = 4 * 3600.0
"""How long a fix may wait for the next novice round to retest it before ``novice-findings`` calls it stale.
A round runs roughly hourly (measured fix-to-retest 48-55 min); flagging the fix the moment it is
recorded woke its resolver before any round could retest it (docs woke 2026-12-26 07:20Z for f-033,
fixed 07:10Z, next round after 07:10Z had not run)."""
FINDING_STATES = ("open", "sent", "fixed", "retested", "disputed")
OPENING = ("open", "sent")
KINDS = ("docs", "program")
RESOLVERS = {"docs": "docs", "program": "genome"}
VERIFY_EXPECT = frozenset({"exit", "check_exit", "contains", "lacks", "file", "absent", "view_role",
                           "view_model", "unread", "signal_state", "wake_would", "doctor_all_explained"})
AUTH_ENV = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_API_KEY", "OPENAI_API_KEY",
            "GEMINI_API_KEY", "HF_TOKEN")
"""Vendor credential variables outside the engine's provider map (its map is read at run time)."""
PROGRAM_WORDS = ("No such file or directory", "not found", "unrecognized arguments",
                 "invalid choice", "unknown role", "Error:", "Traceback (most recent call last)")
OUTPUT_KEEP = 400


def workspace(raw=None) -> Path:
    return Path(raw or os.environ.get("MISHE_NOVICE_WORKSPACE") or WORKSPACE_DEFAULT).resolve()


# --- task set ---------------------------------------------------------------

def load_set(home) -> dict | None:
    """The committed task set, or None when none is, or when it is not a JSON record."""
    path = Path(home) / STATE / SET_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"{path} is unreadable: {exc}") from exc
    data = novice_text.decode_set(text)
    if data is None or not isinstance(data.get("tasks"), list) or not data["tasks"]:
        return None
    return data


def set_version(data: dict) -> str:
    """The hash of the tasks: a reworded task is a new baseline, not progress."""
    return hashlib.sha256(json.dumps(data["tasks"], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def validate_set(data) -> list[str]:
    """Every problem with a task set; empty when it can run."""
    problems = []
    tasks = data.get("tasks") if isinstance(data, dict) else None
    if not isinstance(tasks, list) or not tasks:
        return ["the task set has no tasks"]
    seen = set()
    for task in tasks:
        tid = task.get("id") if isinstance(task, dict) else None
        if not novice_text.task_id_ok(tid):
            problems.append(f"task id {tid!r} is not T01..T99")
            continue
        if tid in seen:
            problems.append(f"task {tid} appears twice")
        seen.add(tid)
        for field in ("goal", "done_when"):
            if not novice_text.text_ok(task.get(field)):
                problems.append(f"task {tid} has no {field}")
        steps = task.get("steps")
        if not isinstance(steps, list) or not steps:
            problems.append(f"task {tid} has no steps")
            continue
        for index, step in enumerate(steps, 1):
            try:
                validate_step(step, f"task {tid} step {index}")
            except ValueError as exc:
                problems.append(str(exc))
    return problems


def validate_step(step, what: str) -> dict:
    """A step is ``run`` (a command line, a timeout and its expected exit) or ``expect`` (a condition).

    Both may carry ``contains``, ``lacks``, ``file``, ``absent``, ``view_role``, ``view_model``,
    ``unread``, ``signal_state``, ``wake_would`` or ``doctor_all_explained``: text conditions read
    the step's own output, ``file``/``absent`` read the sandbox checkout.
    """
    if not isinstance(step, dict):
        raise ValueError(f"{what}: a step is a record")
    out = {}
    if "run" in step:
        if not novice_text.text_ok(step["run"]):
            raise ValueError(f"{what}: run is one command line")
        timeout = step.get("timeout")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 900:
            raise ValueError(f"{what}: run needs a timeout in seconds (up to 900)")
        out["run"] = step["run"]
        out["timeout"] = float(timeout)
    known = {"run", "timeout", "expect_exit", "expect"} | VERIFY_EXPECT
    unknown = sorted(set(step) - known)
    if unknown:
        # A misspelt condition would otherwise be dropped and the step would pass on its exit
        # code alone (a 'contians' typo turned a RED/GREEN check into an exit-0-only assertion).
        raise ValueError(f"{what}: unknown step key(s) {', '.join(unknown)}")
    expect = {name: step[name] for name in step if name in VERIFY_EXPECT}
    if "run" in out:
        code = step.get("expect_exit")
        if code is not None and (isinstance(code, bool) or not isinstance(code, int)):
            raise ValueError(f"{what}: expect_exit is an integer exit code")
        expect["exit"] = 0 if code is None else code
    elif isinstance(step.get("expect"), dict):
        # An expect-only step: its conditions are the record's keys, so it reads the same way as
        # a run's ``contains``/``view_role``/..., and it has no exit of its own.
        expect = dict(step["expect"])
    elif step.get("expect") is not None:
        raise ValueError(f"{what}: expect is a record of conditions, or a run's exit code")
    if "absent" in step and "file" in step:
        raise ValueError(f"{what}: a step checks a file or its absence, not both")
    out["expect"] = expect
    out["why"] = describe(expect)
    return out


def describe(expect: dict) -> str:
    parts = []
    if "exit" in expect:
        parts.append(f"exit {expect['exit']}")
    if "check_exit" in expect:
        parts.append(f"a check report whose child exited {expect['check_exit']}")
    if "contains" in expect:
        parts.append(f"output containing {expect['contains']!r}")
    if "lacks" in expect:
        parts.append(f"output without {expect['lacks']!r}")
    if "file" in expect:
        parts.append(f"file {expect['file']}")
    for name in expect.get("absent", ()):
        parts.append(f"no file or line {name!r}")
    if "view_role" in expect:
        parts.append(f"a view of role {expect['view_role']!r}")
    if "view_model" in expect:
        parts.append(f"a view showing model {expect['view_model']!r}")
    if "unread" in expect:
        parts.append("unread mail in the view")
    if "signal_state" in expect:
        parts.append(f"a view line {expect['signal_state']!r}")
    if "wake_would" in expect:
        parts.append("a wake held")
    if "doctor_all_explained" in expect:
        parts.append("an explanation of every doctor line")
    return " and ".join(parts)


def texts(home) -> dict:
    """Each task's goal and done_when by id: what the role's dossier shows instead of the set file."""
    data = load_set(home) or {"tasks": []}
    return {task["id"]: {"goal": task.get("goal", ""), "done_when": task.get("done_when", "")}
            for task in data["tasks"] if isinstance(task, dict) and novice_text.task_id_ok(task.get("id"))}


# --- conditions -------------------------------------------------------------

def check(expect: dict, *, args, output: str, root: Path, what: str) -> tuple[bool, str]:
    """Run one step's conditions; the first failure names the most direct cause.

    ``args`` is the command's exit code (None for an expect-only step), ``output`` its text, and
    ``root`` the directory ``file``/``absent`` paths are relative to.
    """
    for name in sorted(expect, key=lambda n: n != "exit"):
        if name not in VERIFY_EXPECT:
            raise ValueError(f"{what}: unknown condition {name!r}")
        good, detail = _one(name, expect[name], args, output, root)
        if not good:
            return False, detail
        args = 0 if name == "exit" else args
    return True, ""


def _one(name: str, value, args, output: str, root: Path) -> tuple[bool, str]:
    if name == "exit":
        if isinstance(value, bool) or not isinstance(value, int) or not -255 <= value <= 255:
            raise ValueError(f"exit must be an integer, not {value!r}")
        if args is None:
            return False, "the command did not run"
        return (args == value), f"expected exit {value}, got {args}"
    if name == "check_exit":
        # A `mishe check` report carries the child's own exit: this tells "the check said RED"
        # from "the check never ran" (an exec failure still prints a report, with exit 127).
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"check_exit must be an integer, not {value!r}")
        got = novice_text.report_exit(output)
        return got == value, f"expected the check report's exit to be {value}, it was {got if got is not None else 'absent'}"
    if name in ("contains", "lacks"):
        if not novice_text.text_ok(value):
            raise ValueError(f"{name} must be a non-empty string")
        return (value in output) == (name == "contains"), (
            f"expected the output to contain {value!r}" if name == "contains"
            else f"expected the output not to contain {value!r}")
    if name in ("file", "absent"):
        names = value if name == "absent" else [value]
        if not isinstance(names, list) or not all(novice_text.text_ok(x) for x in names):
            raise ValueError(f"{name} must be a path or a list of paths")
        for item in names:
            found = (Path(root) / item).exists()
            if found != (name == "file"):
                return False, (f"expected file {item!r}" if name == "file" else f"expected {item!r} gone")
        return True, ""
    if name == "view_role":
        header = novice_text.view_header(output)
        return (header is not None and header["role"] == value), f"expected a view of role {value!r}"
    if name == "view_model":
        header = novice_text.view_header(output)
        return (header is not None and header["model"] == value), f"expected the view to show model {value!r}"
    if name == "unread":
        count = novice_text.unread_count(output)
        return (count is not None and count >= 1), "expected the view to show unread mail"
    if name == "signal_state":
        signal, state = novice_text.signal_condition(str(value))
        got = novice_text.signal_states(output).get(signal)
        return got == state, f"expected {value!r}, the view says {got or 'nothing'}"
    if name == "wake_would":
        if value not in ("held", "run", "skip", "wait"):
            raise ValueError("wake_would accepts held, run, skip or wait")
        would = novice_text.plan_would(output)
        return would == value, f"expected the dry run to say {value!r}, it said {would or 'nothing'}"
    if name == "doctor_all_explained":
        if value is not True:
            raise ValueError("doctor_all_explained accepts only true")
        return bool(novice_text.doctor_problems(output)), "expected doctor problem lines to explain"
    raise ValueError(f"unknown condition {name!r}")


# --- sandbox and commands ---------------------------------------------------

def _env(site: Path) -> dict:
    """What a model-authored command runs with: the sandbox site, nothing of the live plant.

    The live plant's ``MISHE_*`` variables are removed (a command that inherited ``MISHE_REPO``
    or ``MISHE_ROLE`` would act on the live checkout) and vendor credential variables are
    removed too, so a command the model writes cannot reach a paid or personal account.
    """
    env = {key: value for key, value in os.environ.items() if not novice_text.plant_variable(key)}
    for key in AUTH_ENV:
        env.pop(key, None)
    # The engine's own provider map is the list of credential variables it reads: deriving the
    # scrub from it keeps the two from drifting (a new provider is scrubbed without an edit here).
    try:
        from .engine_omp import _API_KEY_ENV
    except (ImportError, AttributeError):
        _API_KEY_ENV = {}
    for key in novice_text.credential_variables(_API_KEY_ENV):
        env.pop(key, None)
    # rustup's cargo lives in ~/.cargo/bin, which a service environment's PATH often lacks: the
    # sandbox's install step then reports "cargo not found" (round 8, 2026-12-19). Appended, so a
    # system cargo on PATH still wins.
    cargo_home_bin = Path(os.path.expanduser("~")) / ".cargo" / "bin"
    if cargo_home_bin.is_dir():
        env["PATH"] = os.pathsep.join(part for part in (env.get("PATH", ""), str(cargo_home_bin)) if part)
    # HOME points inside the sandbox, so a command that walks ~ reaches no ~/.mesh, ~/.omp or
    # ~/.claude credential file; PATH stays, because the book's own commands need the tools.
    env["HOME"] = str(site.parent / ".home")
    (site.parent / ".home").mkdir(parents=True, exist_ok=True)
    env["MISHE_SEED_HOME"] = str(site)
    return env


def _exec(argv, *, cwd: Path, site: Path, timeout: float, shell: bool = False) -> tuple[int | None, str]:
    """Run one command. ``shell=True`` runs a newcomer's typed line as the terminal would.

    A task's ``run`` is the exact line the book leads a newcomer to type, redirects included, so
    it goes to ``/bin/sh``; the sandbox's own setup steps are argv and never touch a shell.
    """
    try:
        done = subprocess.run(argv, cwd=str(cwd), env=_env(site), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout, shell=shell)
    except FileNotFoundError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout:g}s"
    except OSError as exc:
        return 126, str(exc)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def _git(args, cwd: Path, *, timeout: float = 600.0) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True,
                          timeout=timeout)


def sandbox(home: Path, workspace: Path, *, timeout: float) -> dict:
    """A fresh clone of the live pin with an initialised, held site inside it.

    Never reuses a directory: a newcomer's leftovers are not part of the next round. The clone
    is fetched from the pin's own worktree, so its HEAD is exactly the commit the plant runs.
    """
    pin = (Path(home) / "runtime" / "current").resolve()
    if not pin.is_dir():
        return {"state": "blocked", "why": f"the live pin is unreadable: {pin}"}
    for name in ("clone", "units"):
        shutil.rmtree(workspace / name, ignore_errors=True)
    workspace.mkdir(parents=True, exist_ok=True)
    clone = workspace / "clone"
    clone.mkdir()
    site = clone / ".mishe-novice"
    try:
        _git(["init", "-q"], clone)
        _git(["fetch", "-q", "--no-tags", str(pin), "HEAD"], clone)
        _git(["checkout", "-q", "FETCH_HEAD"], clone)
        head = novice_text.head_sha(_git(["rev-parse", "HEAD"], clone).stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"state": "blocked", "why": f"the sandbox clone could not be made from {pin}: {exc}"}
    bin_dir = clone / "bin"
    steps = []
    for label, argv in (
            ("init", [str(bin_dir / "mishe"), "init"]),
            ("rust binaries", [str(clone / "tools" / "install-rust-binaries.sh"), str(site)]),
            ("hold", [str(bin_dir / "mishe"), "hold", "on", "--reason", "novice round: no wake may run"]),
            ("sync", [str(bin_dir / "mishe"), "sync", "--unit-dir", str(workspace / "units"),
                      "--no-systemctl", "--no-slices", "--no-enable"])):
        step_timeout = max(timeout, SANDBOX_BUILD_TIMEOUT) if label == "rust binaries" else timeout
        code, out = _exec(argv, cwd=clone, site=site, timeout=step_timeout)
        steps.append({"step": label, "exit": code, "output": novice_text.kept(out, OUTPUT_KEEP)})
        if code != 0:
            return {"state": "blocked", "head": head, "steps": steps,
                    "why": f"the sandbox {label} failed (exit {code}): {novice_text.kept(out, 300)}"}
    return {"state": "ready", "head": head, "steps": steps, "clone": clone, "site": site}


# --- the round --------------------------------------------------------------

def run_round(home, *, now: float, workspace_dir=None, timeout: float = RUN_TIMEOUT,
              only=None, refresh: bool = True) -> dict:
    """One round over the committed set: make the sandbox, run every step, record the round.

    ``refresh=False`` reuses the sandbox already on disk (a developer's iteration); the duty
    never does, so the score is always against a clone made in this round.
    """
    home = Path(home).resolve()
    data = load_set(home)
    if data is None:
        raise ValueError(f"no task set at {home / STATE / SET_FILE}")
    problems = validate_set(data)
    if problems:
        raise ValueError("the task set cannot run: " + "; ".join(problems))
    version = set_version(data)
    work = workspace(workspace_dir)
    made: dict[str, Any] = (sandbox(home, work, timeout=timeout) if refresh
                            else {"state": "blocked", "why": "refresh=False is not supported yet"})
    number = len(rounds(home)) + 1
    record: dict[str, Any] = {"round": number, "at": now, "set": version,
              "sandbox": {"head": made.get("head"), "state": made.get("state"), "why": made.get("why"),
                          "steps": made.get("steps", [])}, "results": {}}
    if made.get("state") != "ready":
        record["brief"] = _write_brief(home, record, data, number)
        _append(home, ROUNDS, record)
        return record
    clone, site = made["clone"], made["site"]
    for task in data["tasks"]:
        if only and task["id"] not in only:
            continue
        record["results"][task["id"]] = _run_task(task, clone, site)
    # Mark the round before it is written: the persisted row and the brief both read after_fix.
    # Only a finding whose *latest* state is fixed marks a first round after the fix; once a
    # later round retests it, later rounds are unaided again.
    latest = latest_findings(home).values()
    for tid, result in record["results"].items():
        result["after_fix"] = any(row.get("status") == "fixed" and row.get("task") == tid
                                  for row in latest)
    record["brief"] = _write_brief(home, record, data, number)
    _append(home, ROUNDS, record)
    _retest(home, record["results"], version, now)
    _record_stuck(home, record["results"], version, now)
    return record


def _run_task(task: dict, clone: Path, site: Path) -> dict:
    steps, stuck = [], None
    for index, raw in enumerate(task["steps"], 1):
        step = validate_step(raw, f"task {task['id']} step {index}")
        output, args = "", None
        if "run" in step:
            args, output = _exec(step["run"], cwd=clone, site=site, timeout=step["timeout"], shell=True)
        ok, why = check(step["expect"], args=args, output=output, root=clone,
                        what=f"task {task['id']} step {index}")
        steps.append({"step": index, "run": step.get("run"), "expect": step["expect"],
                      "expected": step["why"], "exit": args, "ok": ok, "why": why,
                      "output": novice_text.kept(output, OUTPUT_KEEP)})
        if not ok and stuck is None:
            stuck = f"step {index} ({step.get('run') or 'condition'}): {why}"
    verdict = "PASS" if all(step["ok"] for step in steps) else "STUCK"
    return {"verdict": verdict, "after_fix": False, "stuck": stuck, "steps": steps}


def _append(home, name: str, row: dict) -> None:
    path = Path(home) / STATE / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")


def _write_brief(home, record: dict, data: dict, number: int) -> str:
    """The round's brief: what a newcomer would read, what it would type, and what the plant saw."""
    directory = Path(home) / STATE / f"round-{number:03d}"
    directory.mkdir(parents=True, exist_ok=True)
    sandbox_state = record["sandbox"]
    parts = [f"# novice round {number}", "",
             f"task set {record['set'][:12]}, sandbox at {sandbox_state.get('head') or 'no head'}"
             f" ({sandbox_state.get('state')})", ""]
    if sandbox_state.get("why"):
        parts += [f"The sandbox could not be made: {sandbox_state['why']}", ""]
    for task in data["tasks"]:
        result = record["results"].get(task["id"])
        parts.append(f"## {task['id']} — {task['goal']}")
        parts.append(f"Done when: {task['done_when']}")
        if result is None:
            parts += ["", "Not attempted in this round.", ""]
            continue
        parts.append(f"Result: {result['verdict']}" + (" (first round after a fix)" if result["after_fix"] else ""))
        if result.get("stuck"):
            parts.append(f"Stuck: {result['stuck']}")
        parts.append("")
        for step in result["steps"]:
            parts.append(f"{step['step']}. {'PASS' if step['ok'] else 'STUCK'} — {step['run'] or 'condition'}")
            parts.append(f"   expected {step['expected']}; exit {step['exit']}")
            if not step["ok"]:
                parts.append(f"   why: {step['why']}")
            if step.get("output"):
                parts += ["   plant said:"] + [f"   | {line}" for line in novice_text.kept_lines(step["output"], 6)]
        parts.append("")
    text = novice_text.document(parts)
    (directory / "brief.md").write_text(text, encoding="utf-8")
    (Path(home) / STATE / "latest").write_text(f"round-{number:03d}\n", encoding="utf-8")
    return f"{STATE}/round-{number:03d}/brief.md"


def _retest(home, results: dict, version: str, now: float) -> None:
    """A task that passes retests its fix, but only on the task-set version the fix was made on.

    A reworded task is a different question: a pass on a new version says nothing about a fix to
    the old wording, so the finding stays ``fixed`` until a round on its own version passes it, or
    its owner disputes it with evidence; ``novice-findings`` reads RED once ``RETEST_GRACE`` passes
    without that round or a same-version round fails it.
    """
    for tid, result in results.items():
        if result["verdict"] != "PASS":
            continue
        for row in latest_findings(home).values():
            if row.get("task") == tid and row.get("status") == "fixed" and row.get("set") == version:
                _append(home, FINDINGS, dict(row, status="retested", retested_on=version, retested_at=now))


def _record_stuck(home, results: dict, version: str, now: float) -> None:
    """Every stuck step becomes one finding, so the place it got stuck is a record, not prose."""
    known = {(row.get("task"), row.get("step")) for row in latest_findings(home).values()
             if row.get("status") in OPENING}
    for tid, result in results.items():
        for step in result["steps"]:
            if step["ok"] or (tid, step["step"]) in known:
                continue
            output = step.get("output") or ""
            kind = "program" if any(word in output for word in PROGRAM_WORDS) else "docs"
            text = (f"{tid} step {step['step']}: {step.get('run') or 'condition'} — {step['why']}"
                    f"; plant said: {novice_text.kept(output, 300)}")
            _append(home, FINDINGS, {"id": finding_id(home), "at": now, "task": tid, "step": step["step"],
                                     "kind": kind, "resolver": RESOLVERS[kind], "status": "open",
                                     "set": version, "check_by": now + CHECK_BY_DAYS * 86400,
                                     "text": text, "source": "round"})


# --- findings ---------------------------------------------------------------

def findings(home) -> list[dict]:
    """Every finding row in write order; malformed rows are skipped by the adapter."""
    return [row for row in read_json_lines(Path(home) / STATE / FINDINGS) if isinstance(row, dict)]


def latest_findings(home) -> dict:
    """The newest row per finding id (the log is append-only; a later row replaces an earlier one)."""
    out = {}
    for row in findings(home):
        if isinstance(row.get("id"), str):
            out[row["id"]] = row
    return out


def finding_id(home) -> str:
    return f"f-{len(findings(home)) + 1:03d}"


def add_finding(home, *, kind: str | None = None, text: str | None = None, status: str | None = None,
                task: str | None = None, resolver: str | None = None, commit: str | None = None,
                finding: str | None = None, now: float | None = None) -> dict:
    """Record a finding, or a later state row for an existing finding id.

    Without ``finding`` a new id is made and the status defaults to ``open``. With ``finding``
    the row keeps that id and the finding's kind, task, resolver and ``check_by`` date unless
    given, and a status must be stated. The resolver defaults from the kind.
    """
    prior = latest_findings(home).get(finding) if finding else None
    if finding and prior is None:
        raise ValueError(f"no finding {finding!r} to update")
    kind = kind or (prior.get("kind") if prior else None)
    if kind not in KINDS:
        raise ValueError("kind must be docs or program")
    if status is None:
        if prior is not None:
            raise ValueError("a later finding row needs --status")
        status = "open"
    if status not in FINDING_STATES:
        raise ValueError("status must be one of " + ", ".join(FINDING_STATES))
    if prior is None and status == "fixed" and not task:
        # A fix recorded on a brand-new finding without a task has no round that can retest
        # it (measured 2026-12-26 08:05Z: wake 1798272221611800873 meant to mark f-033 fixed
        # but omitted --id and --task, so f-036 was created already fixed and novice-findings
        # went RED for docs at once with "no same-version round can match it"). Mark the
        # existing finding fixed with --id, or create the finding open with --task first.
        raise ValueError("a new finding recorded fixed needs --task: a round retests a fix "
                         "by its task; mark an existing finding fixed with --id instead")
    text = text if text is not None else (prior.get("text") if prior else None)
    if not novice_text.text_ok(text):
        raise ValueError("a finding needs its text")
    now = time.time() if now is None else now
    check_by = prior.get("check_by") if prior else None
    if not isinstance(check_by, (int, float)):
        check_by = now + CHECK_BY_DAYS * 86400
    row = {"id": finding or finding_id(home), "at": now, "kind": kind,
           "resolver": resolver or (prior.get("resolver") if prior else None) or RESOLVERS[kind],
           "status": status, "text": text, "source": "cli", "check_by": check_by}
    # The set version this finding is about: a retest must pass the task on that same version,
    # so a fix recorded by hand is bound to the version current when it is recorded.
    version = prior.get("set") if prior else None
    if not isinstance(version, str):
        try:
            data = load_set(home)
            version = set_version(data) if data is not None else None
        except (ValueError, KeyError):
            version = None
    if version:
        row["set"] = version
    task = task or (prior.get("task") if prior else None)
    if task:
        row["task"] = task
    if commit:
        row["fixed_commit"] = commit
        row["fixed_at"] = now
    if prior is not None and status == "retested":
        row["retested_at"] = now
    _append(home, FINDINGS, row)
    return row


def _fixed_state(row: dict, round_rows: list[dict], now: float) -> tuple[str, str]:
    """Whether a ``fixed`` finding is awaiting its retest round, passed it, failed it, or is overdue.

    A fix is retested by the first round on the same task-set version that runs its task after
    ``fixed_at`` (``_retest``). Until such a round runs, the fix is awaiting the hourly round and
    its resolver owes nothing; flagging it then woke the resolver before the retest could happen.
    A round that ran the task and did not pass it is RED at once, and no round within
    ``RETEST_GRACE`` is overdue.
    """
    fixed_at = row.get("fixed_at", row.get("at"))
    task, version = row.get("task"), row.get("set")
    if not task or not version or not isinstance(fixed_at, (int, float)):
        return "failed", "no same-version round can match it"
    ran = sorted(
        (r for r in round_rows
         if isinstance(r.get("at"), (int, float)) and r["at"] > fixed_at
         and r.get("set") == version and isinstance(r.get("results"), dict)
         and task in r["results"]),
        key=lambda r: r["at"])
    if ran:
        verdict = (ran[-1]["results"].get(task) or {}).get("verdict")
        if verdict == "PASS":
            return "passed", ""
        return "failed", (f"the round of {time.strftime('%Y-%m-%d %H:%MZ', time.gmtime(ran[-1]['at']))} "
                          f"ran it and did not pass ({verdict or 'no verdict'})")
    if now - fixed_at > RETEST_GRACE:
        return "overdue", f"no same-version round ran {task} in {RETEST_GRACE / 3600:g}h"
    return "awaiting", ""


def findings_read(home, *, now: float) -> dict:
    """The ``novice-findings`` verdict: a fix whose retest round failed or never came, or an open finding past its date."""
    rows = list(latest_findings(home).values())
    if not rows:
        return {"verdict": "UNKNOWN", "value": None,
                "why": "no finding recorded yet (a round records one for every step it got stuck on)"}
    round_rows = rounds(home)
    stale, awaiting = [], []
    for row in sorted((r for r in rows if r.get("status") == "fixed"), key=lambda r: r.get("at", 0)):
        state, why = _fixed_state(row, round_rows, now)
        if state == "awaiting":
            awaiting.append(row)
        elif state in ("failed", "overdue"):
            stale.append((row, why))
    undated = sorted((row for row in rows if row.get("status") in OPENING
                      and not isinstance(row.get("check_by"), (int, float))), key=lambda r: r.get("at", 0))
    late = sorted((row for row in rows if row.get("status") in OPENING
                   and isinstance(row.get("check_by"), (int, float)) and row["check_by"] < now),
                  key=lambda r: r["check_by"])
    if stale or late or undated:
        parts = []
        if undated:
            # An open finding nobody can date would otherwise stay GREEN forever: the reader's
            # contract is UNKNOWN-never-a-pass, so an undatable open finding is a problem to name.
            parts.append(f"{len(undated)} open with no check_by date: " + ", ".join(
                f"{row['id']} {row.get('task', '')} {row.get('kind')}" for row in undated[:5]))
        if stale:
            parts.append(f"{len(stale)} fix(es) never retested: " + ", ".join(
                f"{row['id']} {row.get('task', '')} {row.get('kind')} (fixed {row.get('fixed_commit') or 'no commit'}"
                + (f"; {why}" if why else "") + ")"
                for row, why in stale[:5]))
        if late:
            parts.append(f"{len(late)} open past its stated date: " + ", ".join(
                f"{row['id']} by {time.strftime('%Y-%m-%d', time.gmtime(row['check_by']))}" for row in late[:5]))
        return {"verdict": "RED", "value": f"{len(stale) + len(late) + len(undated)} finding(s) owe an answer",
                "why": "; ".join(parts)[:1200]}
    wait = ("; " + ", ".join(f"{row['id']} awaiting its next same-version round" for row in awaiting[:5])
            if awaiting else "")
    return {"verdict": "GREEN", "value": "all answered",
            "why": f"{len(rows)} finding(s): none fixed-but-untested past its retest round, none open past its date{wait}"}


# --- rounds and the score ---------------------------------------------------

def rounds(home) -> list[dict]:
    return [row for row in read_json_lines(Path(home) / STATE / ROUNDS) if isinstance(row, dict)]


def latest_round(home) -> dict | None:
    rows = rounds(home)
    return rows[-1] if rows else None


def unaided_read(home, *, now: float, runs: int = RUNS, max_age: float = MAX_AGE) -> dict:
    """The ``novice-unaided`` verdict for the current task-set version.

    Each task needs ``runs`` PASS in a row on this version, not counting a round that followed
    its own fix (a retest may show a fix works; it does not show the book teaches the way).
    GREEN when every task has them, RED when a task that passed in the recent streak now fails
    or has failed the last ``runs`` rounds, UNKNOWN while a task is still to do, the set has no
    version, or no round is recorded yet. A newest round older than ``max_age`` is UNKNOWN too: a
    round that stops running must not leave its last GREEN standing (measured 2026-12-19: a stale
    record read GREEN indefinitely).
    """
    try:
        data = load_set(home)
    except ValueError as exc:
        return {"verdict": "UNKNOWN", "value": None, "why": f"the task set cannot be read: {exc}"}
    if data is None:
        return {"verdict": "UNKNOWN", "value": None,
                "why": "no task set committed (novice/set.json); the score has no baseline"}
    version = set_version(data)
    mine = [row for row in rounds(home) if row.get("set") == version]
    if not mine:
        return {"verdict": "UNKNOWN", "value": f"set {version[:12]}",
                "why": f"no round recorded on task set {version[:12]} (the first round starts it)"}
    newest_at = mine[-1].get("at")
    if not isinstance(newest_at, (int, float)) or now - newest_at > max_age:
        age = "no timestamp" if not isinstance(newest_at, (int, float)) else f"{now - newest_at:.0f}s old"
        return {"verdict": "UNKNOWN", "value": f"set {version[:12]}",
                "why": f"the newest round on task set {version[:12]} is {age} (bound {max_age:.0f}s): "
                       "nothing has run, so the last score is not evidence"}
    ids = [task["id"] for task in data["tasks"]]
    latest = mine[-1].get("results", {})
    todo = [tid for tid in ids if tid not in latest]
    if todo:
        return {"verdict": "UNKNOWN", "value": f"{len(ids) - len(todo)} of {len(ids)} tasks",
                "why": "still to do: " + ", ".join(todo)}
    # Per task, the newest-first results of this version, stopping at a gap or at a round that
    # followed the task's own fix (that round may show a fix works, not that the book teaches).
    streak = {}
    for tid in ids:
        seen = []
        for row in reversed(mine):
            item = row.get("results", {}).get(tid)
            if item is None or item.get("after_fix"):
                break
            seen.append(item)
        streak[tid] = seen
    regressed, repeated, fresh = [], [], []
    for tid in ids:
        tail = streak[tid]
        if not tail:
            fresh.append(tid)
            continue
        failing = tail[0].get("stuck") or "a step failed"
        if tail[0].get("verdict") == "PASS":
            # GREEN needs a *trailing* run of passes: a pass after a failure is one pass, not two.
            trailing = 0
            for item in tail:
                if item.get("verdict") != "PASS":
                    break
                trailing += 1
            if trailing < runs:
                fresh.append(tid)
            continue
        if any(item.get("verdict") == "PASS" for item in tail[1:]):
            regressed.append(f"{tid} passed and now fails: {failing}")
        elif len(tail) >= runs:
            repeated.append(f"{tid} failed the last {len(tail)} rounds: {failing}")
        else:
            fresh.append(tid)
    if regressed or repeated:
        return {"verdict": "RED", "value": f"{len(regressed) + len(repeated)} task(s) failing",
                "why": "; ".join(regressed + repeated)[:1200]}
    if fresh:
        return {"verdict": "UNKNOWN", "value": f"set {version[:12]}",
                "why": f"needs {runs} unaided passes in a row; not yet for " + ", ".join(fresh)}
    return {"verdict": "GREEN", "value": f"{len(ids)} of {len(ids)} unaided x{runs}",
            "why": f"every task on set {version[:12]} passed unaided in its last {runs} rounds"}


def summary(home, *, now: float) -> str:
    """What ``mishe novice show`` prints: the set, the newest round, the findings and both readings."""
    out = []
    try:
        data = load_set(home)
    except ValueError as exc:
        data, out = None, [f"task set: UNREADABLE — {exc}"]
    if data is None and not out:
        out.append(f"task set: MISSING ({Path(home) / STATE / SET_FILE})")
    elif data is not None:
        problems = validate_set(data)
        out.append(f"task set: {len(data['tasks'])} tasks, version {set_version(data)[:12]}"
                   + ("" if not problems else "; CANNOT RUN: " + "; ".join(problems)))
    row = latest_round(home)
    if row is None:
        out.append("rounds: none recorded yet (mishe novice round runs one)")
    else:
        when = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(row.get("at", 0)))
        sandbox = row.get("sandbox", {})
        out.append(f"newest round: {row.get('round')} at {when}, set {str(row.get('set'))[:12]}"
                   f", sandbox {sandbox.get('state')} at {sandbox.get('head') or 'no head'}")
        for tid, result in row.get("results", {}).items():
            out.append(f"  {tid}: {result.get('verdict')}" + (f" — {result.get('stuck')}" if result.get("stuck") else ""))
        out.append(f"brief: {row.get('brief')}")
    try:
        reads = (("unaided", unaided_read(home, now=now)), ("findings", findings_read(home, now=now)))
    except ValueError as exc:
        # The display path never crashes on the input its reader calls UNKNOWN.
        out.append(f"readings: UNKNOWN — {exc}")
        return "\n".join(out)
    for name, read in reads:
        out.append(f"{name}: {read['verdict']} {read.get('value') or ''} — {read.get('why')}")
    return "\n".join(out)

"""``mishe novice``: run a round, read it, and record findings. Registered into the one ``mishe`` parser."""
from __future__ import annotations

import sys
import time
from pathlib import Path


def register(sub) -> None:
    from .runtime_cli import cmd_runtime

    def add(*args, **kwargs):
        parser = sub.add_parser(*args, **kwargs)
        parser.set_defaults(func=cmd_runtime)
        return parser

    novice = add("novice", help="a small model's round over the newcomer tasks, and its findings").add_subparsers(
        dest="novice_command", required=True)
    p = novice.add_parser("round", help="clone the live pin into a sandbox, run the task set's steps, record the round")
    p.add_argument("--workspace", type=Path, default=None,
                   help="where the sandbox clone goes (default $MISHE_NOVICE_WORKSPACE, else /mnt/mishe-scratch/novice)")
    p.add_argument("--timeout", type=float, default=180.0,
                   help="seconds each sandbox step and task command may take (the rust build step waits at least 420 s)")
    p.add_argument("--only", action="append", default=[], help="run only this task (repeatable)")
    p = novice.add_parser("show", help="the task set, the newest round and both readings, in plain text")
    p = novice.add_parser("latest", help="print the path of the newest round's brief for the model to read")
    finding = novice.add_parser("finding", help="record a finding, or a later state of one").add_subparsers(
        dest="finding_command", required=True)
    p = finding.add_parser("add", help="record one finding, or a later state of one with --id")
    p.add_argument("--kind", choices=("docs", "program"))
    p.add_argument("--text")
    p.add_argument("--status", choices=("open", "sent", "fixed", "retested", "disputed"))
    p.add_argument("--task")
    p.add_argument("--resolver")
    p.add_argument("--commit")
    p.add_argument("--id", help="record a later state row for this existing finding id")
    p = finding.add_parser("list", help="every finding's newest row")


def _round(args, home: Path) -> int:
    from . import novice
    started = time.monotonic()
    record = novice.run_round(home, now=time.time(), workspace_dir=args.workspace,
                              timeout=args.timeout, only=set(args.only) or None)
    sandbox = record.get("sandbox", {})
    print(f"round {record['round']}: sandbox {sandbox.get('state')} at {sandbox.get('head') or 'no head'}"
          + (f" — {sandbox.get('why')}" if sandbox.get("why") else ""))
    for tid, result in record["results"].items():
        line = f"  {tid}: {result['verdict']}"
        if result.get("stuck"):
            line += f" — {result['stuck']}"
        print(line)
    print(f"brief: {Path(home) / record['brief']}")
    print(f"done in {time.monotonic() - started:.1f}s")
    return 0 if sandbox.get("state") == "ready" else 3


def _finding(args, home: Path) -> int:
    from . import novice
    if args.finding_command == "add":
        try:
            row = novice.add_finding(home, kind=args.kind, text=args.text, status=args.status, task=args.task,
                                     resolver=args.resolver, commit=args.commit, finding=args.id)
        except ValueError as exc:
            print(f"mishe: novice finding: {exc}", file=sys.stderr)
            return 2
        print(f"{row['id']} {row['kind']} -> {row['resolver']} ({row['status']})")
        return 0
    rows = sorted(novice.latest_findings(home).values(), key=lambda row: row.get("at", 0))
    if not rows:
        print("no finding recorded yet")
        return 0
    for row in reversed(rows):
        task = f" {row['task']}" if row.get("task") else ""
        print(f"{row['id']} {row['kind']} -> {row['resolver']} {row['status']}{task}: {row['text']}")
    return 0


def run(args) -> int:
    from . import novice
    home = Path(args.home).resolve()
    if args.novice_command == "round":
        return _round(args, home)
    if args.novice_command == "latest":
        row = novice.latest_round(home)
        if row is None:
            print("no round recorded yet (mishe novice round runs one)", file=sys.stderr)
            return 3
        print(Path(home) / row["brief"])
        return 0
    if args.novice_command == "show":
        print(novice.summary(home, now=time.time()))
        return 0
    return _finding(args, home)

#!/usr/bin/env python3
"""Queue and inspect background worker jobs for the room-voice agent.

Usage:
  .venv/bin/python tools/speaker_job.py submit --site SITE --task "self-contained task"
  .venv/bin/python tools/speaker_job.py list --site SITE
  .venv/bin/python tools/speaker_job.py show --site SITE --id JOB_ID

When the agent's speaker-proxy service is running, its JobManager picks up a
queued job file within about 0.2 s and runs the worker model. On completion the
agent is woken with the result and decides what to tell the room.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if "speaker_proxy" in sys.modules:
    proxy = sys.modules["speaker_proxy"]
else:
    _spec = importlib.util.spec_from_file_location("speaker_proxy", _HERE / "speaker_proxy.py")
    proxy = importlib.util.module_from_spec(_spec)
    sys.modules["speaker_proxy"] = proxy
    _spec.loader.exec_module(proxy)
hr = proxy.hr
ht = proxy.ht
if str(_HERE.parent / "src") not in sys.path:
    sys.path.insert(0, str(_HERE.parent / "src"))
from mishe_tauftauf.state_files import read_json  # noqa: E402


def _records(site: Path) -> list[dict]:
    root = proxy._job_root(site)
    out = []
    for path in root.glob("*.json"):
        try:
            record = read_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(record, dict) and isinstance(record.get("id"), str):
            out.append(record)
    out.sort(key=lambda r: r.get("created", 0))
    return out


def _one_line(text: object, limit: int = 240) -> str:
    return ht.one_line(text, limit)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Queue and inspect room-voice background jobs")
    parser.add_argument("command", choices=("submit", "list", "show"))
    parser.add_argument("--site")
    parser.add_argument("--task")
    parser.add_argument("--id", dest="job_id")
    args = ht.parse_argv(parser, argv)
    site = hr.site_root(args.site)

    if args.command == "submit":
        if not args.task or not ht.tidy(args.task):
            parser.error("submit requires --task")
        job_id = proxy.submit_job(site, args.task)
        print(job_id or "empty task refused")
        return 0 if job_id else 2

    records = _records(site)
    if args.command == "list":
        if not records:
            print("no background jobs")
            return 0
        for record in reversed(records[-12:]):
            state = record.get("state", "unknown")
            detail = record.get("task") or ""
            if state == "done" and record.get("result"):
                detail = record.get("result")
            elif state in ("failed", "unknown") and record.get("error"):
                detail = record.get("error")
            print(f"{record.get('id')} {state} {_one_line(detail)}")
        return 0

    if not args.job_id:
        parser.error("show requires --id")
    for record in records:
        if record.get("id") == args.job_id:
            state = record.get("state", "unknown")
            print(f"id: {record.get('id')}")
            print(f"state: {state}")
            print(f"task: {_one_line(record.get('task'), 1000)}")
            result = ht.tidy(str(record.get("result") or ""))
            error = ht.tidy(str(record.get("error") or ""))
            if result:
                print(f"result: {result}")
            if error:
                print(f"error: {error}")
            progress = record.get("progress")
            if isinstance(progress, list) and progress:
                for step in progress[-5:]:
                    if isinstance(step, dict):
                        print(f"progress: {_one_line(step.get('text'))}")
            return 0
    print(f"unknown job: {args.job_id}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

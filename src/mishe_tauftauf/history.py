"""What a role did in earlier wakes, read from the shadow wake-gate ledger.

``decision-log/wake-gate.jsonl`` holds one ``start`` row per wake and one ``end`` row once the
engine settled (``wake_gate_log``). A missing end row means the wake has no recorded
settlement, not success; a wake cut at the hard cap settles with state ``unknown``.

This module is the readable reader of those rows. The ledger is an internal JSONL file, so a
person asking "what did this role do last night" should not have to type a ``jq`` pipeline
against its schema (docs/mesh.md used to document exactly that), and a fresh site with no
ledger yet should hear "no wakes recorded yet" instead of a jq error about a missing file.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import state_files, wake_gate_log

LEDGER = wake_gate_log.LOG_NAME


def _local(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except (TypeError, ValueError, OverflowError):
        return "?"


def wakes(home, role: str) -> list:
    """One entry per wake of ``role``, oldest first, joining each start to its end row.

    Rows are matched by ``key``, not by order: concurrent roles interleave in the ledger and
    a wake's end can be written long after a peer's start. The first start and first end for
    a key win, so a duplicated append cannot turn one wake into two.
    """
    started, ended, order = {}, {}, []
    for row in state_files.read_json_lines(Path(home) / "decision-log" / LEDGER):
        if not isinstance(row, dict) or row.get("role") != role:
            continue
        key, kind = row.get("key"), row.get("kind")
        if not isinstance(key, str):
            continue
        if kind == "start" and key not in started:
            started[key] = row
            order.append((row.get("ts"), key))
        elif kind == "end" and key not in ended:
            ended[key] = row
    result = []
    for _, key in sorted(order, key=lambda item: (item[0] is None, item[0] or 0)):
        start, end = started[key], ended.get(key)
        result.append({
            "key": key,
            "start": start.get("ts"),
            "trigger": start.get("trigger"),
            "reasons": start.get("reasons") or [],
            "state": (end or {}).get("state", "UNKNOWN (no settlement recorded)"),
            "result": (end or {}).get("result"),
            "detail": (end or {}).get("detail") or "",
            "same_dossier_as_last": start.get("same_dossier_as_last"),
        })
    return result


def format_history(role: str, entries: list) -> str:
    """The human view: one block per wake, newest first, with what ended it."""
    if not entries:
        return (f"history: no wakes recorded yet for {role} in decision-log/{LEDGER}"
                " (a fresh site has none until its first dispatch)")
    lines = [f"history: {role}, {len(entries)} recorded wake(s), newest first"]
    for e in reversed(entries):
        result = e["result"] or "no yield"
        line = f"{_local(e['start'])}  {e['state']}  {result}  trigger {e['trigger'] or 'none'}"
        if e["same_dossier_as_last"]:
            line += "  (same dossier as the previous verified wake)"
        if e["detail"]:
            line += f"  -- {e['detail']}"
        lines.append(line)
    return "\n".join(lines)


def as_json(entries: list) -> str:
    return json.dumps(entries, sort_keys=True)

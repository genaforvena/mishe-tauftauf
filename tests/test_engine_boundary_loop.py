"""Counterexamples for the engine loop detector (engine_boundary.note_tool_call).

The field-review wake of 2026-12-09 (cut at its 3300 s hard cap) ran 105 tool calls: 31 of them
were ``sed -i`` edits to one file, drawn from only 6 distinct scripts, with almost no prose. The
3-key rule never fired on it, because the scripts vary call to call and the cycle is 6 long.

The desired-behaviour test is strict xfail until a wider rule lands; the other tests pin the
false-positive side: varied work and edit-plus-read work must stay unflagged.
"""
import json

import pytest

from mishe_tauftauf import engine_boundary as eb


def _call(name, args):
    return json.dumps({"type": "tool_execution_start", "toolName": name, "args": args})


def _run(lines):
    repeat = {}
    for line in lines:
        eb.note_tool_call(line, repeat)
    return repeat


def _sed_edit_loop(n=36):
    # Six distinct scripts cycled on one file: no 3-key cycle exists, so the current rule is blind.
    scripts = [f"s/old{k}/new{k}/" for k in range(6)]
    return [_call("bash", {"command": f"sed -i '{scripts[i % 6]}' src/mishe_tauftauf/wall_patch.py"})
            for i in range(n)]


def _varied_work(n=80):
    # Every call different: a working wake issuing many distinct commands.
    return [_call("bash", {"command": f"rg -n symbol_{i} src"}) for i in range(n)]


def _edit_read_work(n=40):
    # Edits to one file, each followed by a read of that file: productive iteration, not a loop.
    lines = []
    for i in range(n):
        lines.append(_call("bash", {"command": f"sed -i 's/a{i}/b{i}/' src/x.py"}))
        lines.append(_call("bash", {"command": f"sed -n '{i},{i + 5}p' src/x.py"}))
    return lines


def test_varied_work_is_never_flagged():
    assert _run(_varied_work()).get("looping") is None


def test_edit_read_iteration_is_not_flagged():
    assert _run(_edit_read_work()).get("looping") is None


@pytest.mark.xfail(strict=True, reason="field-review 2026-12-09: 6-script sed loop evades the 3-key cycle rule")
def test_sed_edit_loop_is_flagged():
    assert _run(_sed_edit_loop()).get("looping") is True

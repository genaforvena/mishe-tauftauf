"""Literal boundary for presentation arguments and actual engine output.

Only JSON envelopes and terminal control bytes are interpreted. Human content
is opaque: never commands, lifecycle markers, instructions or acceptance.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import textwrap
from pathlib import Path


def fleet_arguments(argv=None):
    parser = argparse.ArgumentParser(description="Show plant budgets and free routes.")
    parser.add_argument("--details", action="store_true", help="include each sibling's account rows")
    parser.add_argument("--once", action="store_true", help="print one frame and exit (the default when stdout is not a tty)")
    return parser.parse_args(argv)


WAKE_YIELD = re.compile(r"-(\d{15,20})\.yield\.json$")
#: A wake's own records, each named KEY<SUFFIX> by the same key as its start marker.
WAKE_RECORD_SUFFIXES = (("start", ".prompt.md"), ("start", ".work-start.json"),
                        ("work", ".work.json"))
WAKE_START_SUFFIXES = tuple(suffix for kind, suffix in WAKE_RECORD_SUFFIXES if kind == "start")


def failed_unit_names(output: str) -> list[str]:
    """Unit names from ``systemctl --plain --no-legend`` rows, one per line; the rest is opaque."""
    names = []
    for row in output.splitlines():
        fields = row.split()
        if fields:
            names.append(fields[0])
    return names


def wake_path_rows(output: str, prefixes) -> dict[str, list[tuple[str, str]]]:
    """{prefix: [(unit, state)]} for ``<prefix>-wake-*.path`` rows of a ``list-unit-files`` table.

    The second column is the unit's enablement state (enabled, disabled, static, …).  The
    longest matching prefix wins, as the failed-unit read assigns a unit to one plant; a
    prefix with no row is present with an empty list, so a caller can tell "no wake path
    installed" from "all disabled".  A row with fewer than two fields names no state and is
    not a unit-file row.
    """
    names = sorted(prefixes, key=len, reverse=True)
    out: dict[str, list[tuple[str, str]]] = {name: [] for name in names}
    for row in output.splitlines():
        fields = row.split()
        if len(fields) < 2:
            continue
        unit, state = fields[0], fields[1]
        if not unit.endswith(".path"):
            continue
        owner = next((name for name in names if unit.startswith(f"{name}-wake-")), None)
        if owner:
            out[owner].append((unit, state))
    return out


def first_line(text: object, limit: int = 100) -> str:
    """A command's error text as one short display line; no interpretation."""
    return brief(text, limit)


def yield_stamp(name: str) -> float | None:
    """Seconds since the epoch from a ``wake-<role>-<ns>.yield.json`` name, or None.

    The nanosecond stamp is the wake's start, written by the wake itself; a name that does
    not carry one is not a yield record.
    """
    match = WAKE_YIELD.search(name)
    return int(match.group(1)) / 1e9 if match else None


def wake_record(name: str) -> tuple[str, str] | None:
    """(kind, nanosecond key) from a wake file name: ``yield``, ``start``, ``work`` or None.

    The wake key is the last dash-separated field of the name's stem, so a role with a
    dash in it still reads. ``start`` is a ``.prompt.md`` or ``.work-start.json`` marker,
    written before the wake runs; ``yield`` is its ``.yield.json`` receipt and ``work`` its
    ``.work.json`` factual output, written when the wake ends. A name of neither shape is
    not a wake record.
    """
    if WAKE_YIELD.search(name):
        return "yield", name.rsplit("-", 1)[1].split(".", 1)[0]
    for kind, suffix in WAKE_RECORD_SUFFIXES:
        if name.endswith(suffix):
            stem = name[:len(name) - len(suffix)]
            head, _, key = stem.rpartition("-")
            if head.startswith("wake-") and 15 <= len(key) <= 20 and key.isdigit():
                return kind, key
    return None


def wake_key_parts(key: str) -> tuple[str, int] | None:
    """(role, nanosecond stamp) of a wake key ``wake-<role>-<nanoseconds>``, or None.

    The stamp is the key's last dash-separated field, so a role with a dash in it
    (``field-review``) reads whole. One reader for both pieces keeps the shape in
    this boundary instead of in every caller that scans ``wakes/``.
    """
    head, _, stamp = key.rpartition('-')
    if not stamp.isdigit() or not head.startswith('wake-'):
        return None
    return head[len('wake-'):], int(stamp)



def safe(text: object) -> str:
    return ''.join(c if c in '\n\t' or c.isprintable() else '?' for c in str(text))


def brief(text: object, limit: int = 300) -> str:
    """Whitespace-only display compression; no interpretation of human prose."""
    value = ' '.join(safe(text).split())
    return value[:limit] + (' … [excerpt]' if len(value) > limit else '')


def _content_text(value) -> str:
    if not isinstance(value, dict) or not isinstance(value.get('content'), list):
        return ''
    return '\n'.join(part['text'] for part in value['content']
                     if isinstance(part, dict) and part.get('type') == 'text'
                     and isinstance(part.get('text'), str))


def _tool_args(args) -> str:
    """Tool arguments as words: a command as typed, other fields as name: value pairs."""
    if isinstance(args, dict):
        command = args.get('command')
        if isinstance(command, str):
            return command
        return '; '.join(f'{k}: {v}' for k, v in args.items() if isinstance(v, (str, int, float, bool)))[:400] or '(no arguments)'
    return str(args)[:400] if args is not None else '(no arguments)'


def _block_token(line: str) -> str:
    """The renderer token that opens a block: '[tool output]' in '[tool output] {..}'.

    A bracketed label ends at its first ']'. A line with no bracket (an UNKNOWN fault) has no
    label beyond its first word, and returning the whole sentence would re-open the block as
    prose that merely starts with UNKNOWN.
    """
    close = line.find(']')
    if line.startswith('[') and close >= 0:
        return line[:close + 1]
    return line.split(' ', 1)[0]


def stream_tail(text: str, limit: int) -> str:
    """The last `limit` characters of a rendered stream, always headed by that block's own label.

    `stream_text` emits blocks that each open with a renderer line ('[tool output] ',
    '[assistant] ', ...). A raw character cut can land inside a block and drop that line, so
    the block's content reads as the renderer's own prose — a tool that dumped a JSON record
    becomes a pane full of machine syntax. So the bound is taken just past the line the cut
    lands in: that block's opening token (e.g. '[tool output]') and then the lines after the
    cut. A cut that lands exactly on a block boundary keeps whole blocks instead.
    """
    cut = len(text) - limit
    offset, token = 0, None
    for line in text.splitlines(keepends=True):
        if line.startswith(RENDERER_LINES):
            if offset >= cut and len(text) - offset <= limit:
                return text[offset:]          # the cut landed on a block boundary: keep whole blocks
            # Only a bracketed line opens a block. A tool's own output can start with the word
            # UNKNOWN, and re-opening with that sentence would lose the block's real label.
            if line.startswith('['):
                token = _block_token(line.rstrip('\n'))
        offset += len(line)
        if offset > cut:
            break
    if token is None:
        return text[cut:]                     # no renderer line at all: nothing labels the fragment
    return token + '\n' + text[offset:]


CODEX_QUIET = {'thread.started', 'turn.started'}


def _codex_error(event: dict) -> str:
    error = event.get('error')
    text = error.get('message') if isinstance(error, dict) else error if isinstance(error, str) else event.get('message')
    return str(text or event.get('type'))[:300]


def _codex_item(kind: str, item) -> str:
    """One codex ``exec --json`` item as the renderer lines the omp decoder already produces ('' = nothing to show)."""
    if not isinstance(item, dict) or not isinstance(item.get('type'), str):
        raise ValueError('codex item missing')
    what = item['type']
    if what == 'agent_message':
        text = item.get('text')
        return '[assistant] ' + text if kind == 'item.completed' and isinstance(text, str) and text else ''
    if what == 'command_execution':
        if kind == 'item.started':
            return '[tool bash] ' + str(item.get('command', ''))
        if kind == 'item.completed':
            failed = item.get('exit_code') not in (0, None)
            body = item.get('aggregated_output')
            return ('[tool error] ' if failed else '[tool output] ') + (body if isinstance(body, str) and body else '[no output]')
        return ''
    if what == 'file_change':
        if kind != 'item.completed':
            return ''
        changes = item.get('changes') if isinstance(item.get('changes'), list) else []
        paths = ', '.join(f"{c.get('kind', '?')} {c.get('path', '?')}" for c in changes if isinstance(c, dict))
        return '[tool file_change] ' + (paths or '(no paths listed)')
    if what == 'mcp_tool_call':
        return '[tool mcp] ' + f"{item.get('server', '?')}.{item.get('tool', '?')}" if kind == 'item.started' else ''
    if what == 'web_search':
        return '[tool web_search] ' + str(item.get('query', '')) if kind == 'item.started' else ''
    if what == 'error':
        return '[provider notice] ' + str(item.get('message', 'codex notice'))[:300] if kind == 'item.completed' else ''
    if what in ('reasoning', 'todo_list'):
        return ''
    raise ValueError(f'codex item type {what!r} is not decoded')


def _line_of(text: str) -> str:
    """A result's own text, without the label and the engine's trailing newline, for deciding a repeat."""
    for label in TOOL_LABELS:
        if text.startswith(label):
            text = text[len(label):]
            break
    return text.strip()


def _collapse_repeated_results(lines: list[str], finished_outputs: set[int],
                               call_at: dict[int, str | None]) -> list[str]:
    """Count repeated finished results of one call.

    With call ids, a call's results are grouped by call, not by adjacency: parallel calls finish out
    of order and can land between one call's own repeats. Two equal results from different calls (two
    scans both printing GREEN) are different work, not one result printed twice. A call whose finished
    text changes (a background call that says "Task launched" and later "Task failed") keeps both
    texts: only a repeat of the same text is counted, because distinct outcomes are not repetitions.
    A stream with no call ids is rendered serially, so there only an adjacent repeat is counted, as before.
    """
    rendered = list(lines)
    counted: dict[str, tuple[int, int, str]] = {}  # call id -> (slot, times seen, last result text)
    last_anon = None  # (slot, result text, times seen, index of the previous finished output)
    for index, line in enumerate(lines):
        if index not in finished_outputs:
            continue
        text = _line_of(line)
        call = call_at.get(index)
        if call is None:
            between = lines[last_anon[3] + 1:index] if last_anon else []
            if (last_anon is not None and last_anon[1] == text
                    and all(s.startswith('[tool ') and not s.startswith(TOOL_LABELS) for s in between)):
                slot, _, count, _ = last_anon
                count += 1
                rendered[slot] = f'{line} (repeated {count} times)'
                last_anon = (slot, text, count, index)
                rendered[index] = ''
            else:
                last_anon = (index, text, 1, index)
        else:
            slot, count, previous = counted.get(call, (index, 0, text))
            if previous != text:
                counted[call] = (index, 1, text)
                continue
            count += 1
            counted[call] = (slot, count, text)
            if slot != index:
                rendered[slot] = f'{line} (repeated {count} times)'
                rendered[index] = ''
    return [line for position, line in enumerate(rendered) if line or not lines[position]]


def _raw_excerpt(line: str, limit: int = 300) -> str:
    """A bounded excerpt of a raw record an UNKNOWN line cites as evidence.

    A corrupt retained line can be hundreds of kilobytes (a truncated
    agent_end repeats the whole conversation); citing it whole floods the
    pane and, once a tail cut lands inside it, drops the UNKNOWN label that
    marks it as evidence. The label and the failure stay; the bulk stays in
    the retained file.
    """
    return line[:limit] + ('…' if len(line) > limit else '')

def stream_text(text: str) -> str:
    """Decode OMP JSON-lines at the literal output boundary, never as actions."""
    out, pending = [], ''
    # Parallel calls can interleave their updates. Older streams without call IDs
    # share the None slot, which preserves their serial rendering.
    pending_outputs: dict[str | None, int] = {}
    call_of_output: dict[int, str | None] = {}  # a finished output's call, so equal results of different calls stay distinct
    finished_outputs: set[int] = set()
    # Pure bookkeeping of the OMP stream, never shown; agent start/end stay visible as the bounds of the run.
    quiet = {'session', 'turn_start', 'turn_end', 'message_start', 'tool_stream_update', 'thinking_level_changed'}
    lifecycle = {'agent_start', 'agent_end'}
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get('type'), str):
                raise ValueError('event envelope missing')
            kind = event['type']
            if kind == 'message_update':
                delta = event.get('assistantMessageEvent')
                if not isinstance(delta, dict):
                    raise ValueError('assistant event missing')
                if delta.get('type') == 'text_delta':
                    if not isinstance(delta.get('delta'), str):
                        raise ValueError('text delta missing')
                    pending += delta['delta']
                elif delta.get('type') == 'error':
                    out.append('[assistant error] ' + str(delta.get('reason', 'unknown')))
                # Thinking and incomplete tool arguments are not display text.
                continue
            if kind == 'message_end':
                message = event.get('message')
                if not isinstance(message, dict):
                    raise ValueError('message missing')
                if message.get('role') == 'assistant':
                    completed = _content_text(message)
                    if completed or pending:
                        out.append('[assistant] ' + (completed or pending))
                    pending = ''
                continue
            if pending:
                out.append('[assistant] ' + pending)
                pending = ''
            if kind in {'tool_execution_start', 'tool_execution_update', 'tool_execution_end'}:
                raw_id = event.get('toolCallId')
                call_id = raw_id if isinstance(raw_id, str) else None
                if kind == 'tool_execution_start':
                    out.append('[tool ' + str(event.get('toolName', '?')) + '] ' + _tool_args(event.get('args')))
                    pending_outputs.pop(call_id, None)
                    continue
                finished = kind == 'tool_execution_end'
                key = 'result' if finished else 'partialResult'
                content = _content_text(event.get(key))
                label = 'tool error' if event.get('isError') is True else 'tool output'
                line_text = '[' + label + '] ' + (content or '[non-text result; see raw record]')
                position = pending_outputs.get(call_id)
                if position is None:
                    position = len(out)
                    out.append(line_text)
                else:
                    out[position] = line_text
                if finished:
                    # A background task can report new progress after its launch
                    # result. Those updates will share a new slot.
                    pending_outputs.pop(call_id, None)
                    finished_outputs.add(position)
                    call_of_output[position] = call_id
                else:
                    pending_outputs[call_id] = position
            elif kind == 'auto_retry_start':
                out.append('[provider retry] attempt ' + str(event.get('attempt', '?')) + ': '
                           + str(event.get('errorMessage') or event.get('error') or 'provider error')[:300])
            elif kind == 'auto_retry_end':
                out.append('[provider retry succeeded]' if event.get('success') is True
                           else '[provider error] ' + str(event.get('finalError', 'retry failed')).splitlines()[0][:300])
            elif kind in CODEX_QUIET:
                continue
            elif kind == 'turn.completed':
                out.append('[agent_end]')
            elif kind in ('turn.failed', 'error'):
                out.append('[provider error] ' + _codex_error(event))
            elif kind in ('item.started', 'item.updated', 'item.completed'):
                decoded = _codex_item(kind, event.get('item'))
                if decoded:
                    out.append(decoded)
            elif kind in quiet:
                continue
            elif kind in lifecycle:
                out.append('[' + kind + ']')
            else:
                out.append('UNKNOWN event ' + kind + '; raw: ' + _raw_excerpt(line))
        except (ValueError, TypeError) as exc:
            out.append('UNKNOWN stream record: ' + str(exc) + '; raw: ' + _raw_excerpt(line))
    if pending:
        out.append('[assistant] ' + pending)
    return '\n'.join(_collapse_repeated_results(out, finished_outputs, call_of_output)) or '[waiting for stream events]'


def progress_text(path: Path) -> str:
    """What a running wake is doing, for a progress block: its latest words and its latest tool call.

    Tool output is left out (it is the noise: timings, listings); the retention preamble of a huge file is dropped too."""
    lines = [ln for ln in output_text(path).splitlines()
             if not ln.startswith(('[retained tail', 'UNKNOWN leading stream event truncated'))]
    said = [i for i, ln in enumerate(lines) if ln.startswith('[assistant] ')]
    called = [ln for ln in lines if ln.startswith('[tool ') and not ln.startswith(('[tool output]', '[tool error]'))]
    out = []
    if said:
        block = []
        for ln in lines[said[-1]:]:
            if ln.startswith('[') and not ln.startswith('[assistant] '):
                break
            block.append(ln)
        out.append('\n'.join(block).replace('[assistant] ', 'says: ', 1)[:600])
    if called:
        out.append('last call: ' + called[-1][:200])
    return '\n'.join(out) or '[waiting for stream events]'


def _is_unknown_fault(line: str) -> bool:
    """A renderer-generated UNKNOWN fault line, as opposed to an assistant's own prose.

    `stream_text` emits exactly two fault shapes: 'UNKNOWN event <kind>; raw: …'
    for an unrecognised event type and 'UNKNOWN stream record: …; raw: …' for a
    record that fails to parse. An assistant message may legitimately contain a
    line beginning 'UNKNOWN' ('UNKNOWN: probe unavailable'); breaking there
    would silently drop the rest of its answer. `output_view`'s own 'UNKNOWN:'
    prefix lines are added after `final_answer` runs, so they never reach here.
    """
    return line.startswith(('UNKNOWN event ', 'UNKNOWN stream record:'))


def final_answer(text: str) -> str:
    """A finished OMP wake as a Claude wake reads: the last assistant message, with a count of the tool calls behind it.

    `text` is the decoded stream from `stream_text`; a stream that never produced an assistant message is returned whole."""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith('[assistant] ')]
    calls = sum(1 for ln in lines if ln.startswith('[tool ') and not ln.startswith(('[tool output]', '[tool error]')))
    if not starts:
        # A wake that ended without a final message (a provider error, a kill): the failure lines, not the whole stream.
        faults = [ln for ln in lines if ln.startswith(('[provider', '[assistant error')) or _is_unknown_fault(ln)]
        return (f'({calls} tool calls; the wake ended without a final message)\n' + '\n'.join(faults[-5:])).rstrip()
    tail = []
    finished = any(ln.startswith('[agent_end]') for ln in lines[starts[-1]:])
    for ln in lines[starts[-1]:]:
        # The closing message ends at the next tool call, tool output or fault line: a wake killed mid-work
        # (timeout) has no [agent_end], and everything after its last words is tool output, not an answer.
        if ln.startswith(('[agent_end]', '[tool ', '[provider', '[assistant error')) or _is_unknown_fault(ln):
            break
        tail.append(ln)
    answer = '\n'.join(tail).replace('[assistant] ', '', 1)
    if len(answer.strip()) < 120 and len(starts) > 1:
        # A terse closing line ("Yielded verified.") says little: show what the mind said just before it too.
        before = []
        for i in starts[-3:-1]:
            block = []
            for ln in lines[i:]:
                if _is_unknown_fault(ln):
                    break
                if ln.startswith('[') and not ln.startswith('[assistant] ') and block:
                    break
                block.append(ln)
            before.append('\n'.join(block).replace('[assistant] ', '', 1))
        answer = '\n'.join(before + [answer])
    note = '' if finished else '(the wake did not finish: no closing message; these are its last words)\n'
    return (f'({calls} tool calls)\n' if calls else '') + note + answer


def cut(text: object, limit: int = 150) -> str:
    """One display line: control bytes neutralised, trimmed, ended with an ellipsis if shortened."""
    value = safe(text).strip()
    return value if len(value) <= limit else value[:limit - 1] + '…'


def would_cut(text: object, limit: int = 150) -> bool:
    """Whether `cut` would shorten this text."""
    return len(safe(text).strip()) > limit


def wall_lines(text: str) -> list[str]:
    """Non-blank lines of a wall, kept as written (markdown is prose, not interpreted)."""
    return [ln for ln in (safe(x).rstrip() for x in text.splitlines()) if ln.strip()]


def last_lines(text: str, count: int) -> str:
    """The last `count` lines of text this program wrote itself (a pane log)."""
    return '\n'.join(text.splitlines()[-count:])


def file_tail_lines(path, count: int, tail_bytes: int) -> list[str]:
    """The last `count` non-empty lines of a conversation log other programs write (opaque human text)."""
    with open(path, 'rb') as handle:
        handle.seek(0, 2)
        handle.seek(max(0, handle.tell() - tail_bytes))
        text = handle.read().decode('utf-8', 'replace')
    return [row for row in text.splitlines() if row.strip()][-count:]


def wake_key(path: Path) -> str:
    """The wake key of a retained file named KEY.prompt.out.EXT (keys contain no dot).

    The key is the whole stem, e.g. `wake-genome-1793818293409683255`: exactly what `wake._key` generates and
    what the dispatch record, the snapshot and the yield receipt are named by. It is not the part after the role.
    """
    return path.name.partition('.')[0]


_WAKE_LISTING: dict[tuple[str, str, int, int], list[tuple[os.stat_result, Path]]] = {}


def wake_outputs(directory, role: str):
    """(stat, path) of the role's retained wake outputs, matched by file name.

    ``Path.glob`` matches its pattern from the root down, so it re-stat and re-match every
    file in the directory for every pane, every poll: 37k retained wakes and 70 panes made
    that the largest idle CPU user on the plant (plant-cpu-throttle, 2026-12-11 23:38Z:
    view-host 1.4 cpu). Deciding what a retained file name means is a boundary rule, so the
    match lives here; the caller only sorts and reads the mtimes.

    The name match is memoised per process on the directory's own (mtime_ns, size): a
    create or unlink changes both, so a new or removed wake is never masked, while an
    idle poll of an unchanged directory costs one stat instead of a 37k-entry scan
    (measured 0.035 s per idle poll, 70 panes). The stats are kept in the memo and are
    the ones taken when the directory last changed; a caller that needs a file's
    current mtime reads it from the path (``plant_view._wake_outputs`` does for the
    printed set, and a settled wake's mtime only matters once it is new).
    """
    directory = Path(directory)
    prefix = f'wake-{role}-'
    try:
        stamp = directory.stat()
    except OSError:
        return []
    key = (str(directory), prefix, stamp.st_mtime_ns, stamp.st_size)
    cached = _WAKE_LISTING.get(key)
    if cached is not None:
        return cached
    try:
        with os.scandir(directory) as entries:
            rows = [(entry.stat(), directory / entry.name) for entry in entries
                    if entry.name.startswith(prefix) and '.prompt.out.' in entry.name]
    except OSError:
        return []
    if len(_WAKE_LISTING) >= 8:
        _WAKE_LISTING.clear()
    _WAKE_LISTING[key] = rows
    return rows


#: The retained record names the wakes pane reads, and the kind each one is.
#: A record's name is a machine-written file name, so deciding what a name
#: means is an interpretation of external text and belongs at this boundary.
RECORD_KINDS = (
    ('.snapshot.json', 'wake'),
    ('.yield.json', 'settled'),
    ('.work.json', 'output'),
)

#: The name a started-but-unfinished wake leaves behind.
START_SUFFIX = '.work-start.json'

#: The name a running wake's engine output is retained under, before its extension.
OUTPUT_PREFIX = '.prompt.out.'


def record_kind(name: str) -> str | None:
    """The kind of retained record this file name names, or None."""
    for suffix, kind in RECORD_KINDS:
        if name.endswith(suffix):
            return kind
    return None


def record_names(names: list[str]) -> list[tuple[str, str]]:
    """The (kind, name) pairs of the retained records among these file names.

    Names that name no retained record are skipped: the pane reads records, not
    every file the wakes directory happens to hold.
    """
    found = []
    for name in names:
        kind = record_kind(name)
        if kind is not None:
            found.append((kind, name))
    return found


def start_names(names: list[str]) -> list[str]:
    """The names of the wakes that have started and not yet finished."""
    return [name for name in names if name.endswith(START_SUFFIX)]


def read_records(names: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    """The retained records and the started wakes among these file names.

    One pass over the names: the pane polls this every few seconds over a
    directory of thousands of retained files.
    """
    records = []
    starts = []
    for name in names:
        kind = record_kind(name)
        if kind is not None:
            records.append((kind, name))
        elif name.endswith(START_SUFFIX):
            starts.append(name)
    return records, starts


def keyed_records(names: list[str]) -> tuple[dict[str, list[str]], set[str]]:
    """Per wake key, its output names (sorted) and whether it has a terminal record.

    The progress scan asks this per running start; globbing the retained directory for each one was several
    CPU-seconds per poll. Deciding what a name means stays here with record_kind.
    """
    outputs: dict[str, list[str]] = {}
    settled = set()
    for name in names:
        key = wake_key(Path(name))
        if name.startswith(key + OUTPUT_PREFIX):
            outputs.setdefault(key, []).append(name)
        elif name in (key + '.work.json', key + '.yield.json'):
            settled.add(key)
    for found in outputs.values():
        found.sort()
    return outputs, settled


RAW_OPEN, RAW_CLOSE = '[raw unreadable bytes follow]', '[end of raw bytes]'

# A command's output is content the mind asked for and read, not chrome the renderer printed: a tool may
# legitimately print JSON, dicts, paths or epochs. The block runs from its label to the next renderer line,
# and a command may print a line that looks like one, so the end is a known renderer line, not any bracket.
TOOL_LABELS = ('[tool output]', '[tool error]')
# Every tool line opens a block of content the mind produced: the call's own arguments (a command as typed,
# an edit's bytes — both can span lines) and the output that call printed. A pane's machine-syntax reading is
# about the renderer's own chrome, so these blocks are held together and only a known renderer line closes one.
# checks/wakes-view-engines.py states the same rule for the same bytes.
TOOL_CONTENT_OPENS = ('[tool ',)
RENDERER_LINES = ('[assistant', '[tool ', '[provider ', '[agent_', '[rendered tail]', '[retained tail;',
                  '[raw unreadable bytes follow]', '[end of raw bytes]', '[waiting for stream events',
                  '[final text truncated', '[output truncated', '[the mind returned no final text',
                  'UNKNOWN')

# Machine syntax a person should never have to read in a pane: JSON/dict keys, a
# line that opens or closes a structure, escaped newlines, epoch numbers and the
# interpreter's private path. Lines marked UNKNOWN, the delimited raw block and
# what a tool call carried (its own arguments and its printed output,
# TOOL_CONTENT_OPENS) are deliberate evidence and are exempt.
_MACHINE = (
    (re.compile(r'^\s*[\[{]\s*($|["\'{\[])|^\s*[\]}],?\s*$'), 'a line that opens or closes a JSON structure'),
    (re.compile(r'"[A-Za-z_][\w-]*"\s*:|\'[A-Za-z_][\w-]*\'\s*:\s'), 'a quoted key (JSON or dict)'),
    (re.compile(r'\\[nrt]'), 'an escaped newline or tab'),
    (re.compile(r'(?<![\w.])1[5-9]\d{8}(\.\d+)?(?![\w])'), 'a raw epoch time'),
    (re.compile(r'\.venv/'), 'the interpreter private path'),
    (re.compile(r'[\x00-\x08\x0b-\x1f\x7f]'), 'a control byte'),
)


# Prose a mind wrote itself: a wake's answer, the wall excerpt and mail text. A mind cites commands, paths, times and
# snippets to explain things, so inside these blocks only a structure line (one that opens or closes a JSON structure,
# the signature of a dumped record) and a control byte count. Everything else the renderer prints is held to every rule.
_PROSE_OPENS = ('══ model', '── final output', 'Wall (', 'Unread mail for')
_PROSE_CLOSES = ('Changes in git during this wake', 'Made no commits', 'Changes UNKNOWN', 'Uncommitted in the shared',
                 '▶ wake started', '══ model', 'IDLE / UNKNOWN', 'Signals ', 'Signals:', 'Next due', 'Intentions UNKNOWN',
                 'Mail UNKNOWN', 'Wall UNKNOWN')
_PROSE_RULES = ('a line that opens or closes a JSON structure', 'a control byte')


def readable_detail(text: object, limit: int = 90, *, evidence_source: str = 'the signal') -> str:
    """Keep the words before machine detail, or point to the source when none remain."""
    value = brief(text, limit)
    first = min((m.start() for pattern, _ in _MACHINE
                 if (m := pattern.search(value))), default=None)
    if first is None:
        return value
    head = value[:first].rstrip().rstrip('=:').rstrip()
    return (head + ' … [machine detail omitted]') if head else f'(see {evidence_source} for machine detail)'


#: Fields a producer's structured detail uses to carry its own words, and their reading order.
_DETAIL_FIELDS = ('reason', 'note')
#: A body status in these words is not news; any other status is what a reader came for.
_DETAIL_OK = ('ok', 'live', 'green')
_MACHINE_HEAD = re.compile(r'^\s*[\[{]')


def _detail_phrases(value, path: str = '', depth: int = 0) -> list[tuple]:
    """(badness, order, phrase) for each status and human field of a producer's structured detail.

    Badness 0 is a problem, 1 an ordinary field, 2 an ok status, so sorting puts a stale
    body and its reason ahead of every ok one while keeping document order within a rank.
    """
    if depth > 3:
        return []
    if isinstance(value, list):
        return [p for index, item in enumerate(value[:8]) for p in _detail_phrases(item, f'{path}{index}', depth + 1)]
    if not isinstance(value, dict):
        return []
    found: list[tuple] = []
    for field in ('status', *_DETAIL_FIELDS):
        text = value.get(field)
        if not isinstance(text, str) or not text.strip() or _MACHINE_HEAD.search(text):
            continue
        if field == 'status':
            ok = text.split()[0].lower() in _DETAIL_OK
            # An ok status is not news; a problem is named after its body, before its reason.
            found.append((2 if ok else 0, len(found), f'{text.strip() if ok else path + text.strip()}'))
        else:
            found.append((0 if field == 'reason' else 1, len(found), f'{field} {text.strip()}'))
    for key, item in value.items():
        if key not in ('status', 't', *_DETAIL_FIELDS):
            found += _detail_phrases(item, f'{key} ', depth + 1)
    return found


def readable_structured_detail(text: object, limit: int = 90) -> str:
    """Readable detail for a reason that is a producer's structured document.

    A JSON detail puts its keys first, so ``readable_detail`` finds machine syntax at
    character 0 and keeps no words at all ("(see the signal for machine detail)"); the
    household-phones reason did exactly that and the verdict line named no phone or cause
    (2026-12-18). The document itself is still parsed only to skip it: a dict's ``status``,
    ``reason`` and ``note`` strings are quoted as the producer wrote them, and a field
    holding another structure is skipped rather than dumped. An ok status is not news, so
    it is quoted only when nothing else is ("redmi10 stale …; live; ok" named a healthy
    Note3 body app after the cause, 2026-12-18). Plain prose goes through
    ``readable_detail`` unchanged. With no human field left the source is still named.
    """
    value = safe(text).strip()
    if not value.startswith(('{', '[')):
        return readable_detail(text, limit)
    try:
        data = json.loads(value)
    except ValueError:
        return readable_detail(text, limit)
    phrases = sorted(_detail_phrases(data))
    if not phrases:
        return '(see the signal for machine detail)'
    if phrases[0][0] < 2:
        phrases = [p for p in phrases if p[0] < 2]
    out = brief('; '.join(phrase for _, _, phrase in phrases), limit)
    return out if not _MACHINE_HEAD.search(out) else readable_detail(out, limit)


def machine_syntax(text: str) -> list[str]:
    """Describe each non-exempt line of a rendered pane that is not human text."""
    found, raw, prose, tool = [], False, False, False
    for number, line in enumerate(text.splitlines(), 1):
        if line.strip() == RAW_OPEN:
            raw = True
        if raw or line.startswith('UNKNOWN'):
            raw = raw and line.strip() != RAW_CLOSE
            continue
        if line.startswith(TOOL_CONTENT_OPENS):
            tool = True
        elif line.startswith(RENDERER_LINES):
            tool = False
        if tool:
            continue
        if line.startswith(_PROSE_CLOSES):
            prose = False
        for pattern, reason in _MACHINE:
            if prose and reason not in _PROSE_RULES:
                continue
            if pattern.search(line):
                found.append(f'line {number}: {reason}: {line.strip()[:80]}')
                break
        if line.startswith(_PROSE_OPENS):
            prose = True
    return found


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:           # an integer too large for a float is unreadable, not a crash
        return None
    return number if number == number and abs(number) != float('inf') else None


def envelope_facts(value: object) -> dict | None:
    """Decode a ``claude -p --output-format json`` result envelope.

    Returns the facts a human wants (model, turns, duration, cost, tokens,
    outcome) plus the final ``text``; None when the value is not that envelope.
    The model comes from the keys of ``modelUsage``: it is what actually ran.
    """
    if not isinstance(value, dict) or not isinstance(value.get('result'), str):
        return None
    usage = value.get('usage') if isinstance(value.get('usage'), dict) else {}
    parts = [_number(usage.get(k)) for k in ('input_tokens', 'cache_creation_input_tokens',
                                              'cache_read_input_tokens')]
    models = value.get('modelUsage')
    duration = _number(value.get('duration_ms'))
    denials = value.get('permission_denials')
    return {
        'text': value['result'],
        'models': [m for m in models if isinstance(m, str)] if isinstance(models, dict) else None,
        'turns': _number(value.get('num_turns')),
        'seconds': duration / 1000 if duration is not None else None,
        'cost': _number(value.get('total_cost_usd')),
        'tokens_in': sum(p for p in parts if p is not None) if any(p is not None for p in parts) else None,
        'tokens_out': _number(usage.get('output_tokens')),
        'error': value.get('is_error') is True,
        'subtype': value.get('subtype') if isinstance(value.get('subtype'), str) else None,
        'stop': value.get('stop_reason') if isinstance(value.get('stop_reason'), str) else None,
        'denials': len(denials) if isinstance(denials, list) else None,
    }


def output_view(path: Path, limit: int = 16000, final: bool = False) -> tuple[dict | None, str]:
    """Return (envelope facts or None, human text) for one retained engine output.

    Parsed JSON is never echoed: a recognised envelope shows its ``result`` text,
    an unrecognised one shows a one-line UNKNOWN. Only bytes that fail to parse
    are shown raw, labelled UNKNOWN, so that failure evidence stays visible.
    """
    # OMP's terminal agent_end can repeat a large conversation. Read a bounded
    # event window so that its preceding message_end remains available, then
    # bound the rendered text separately. Never dump a cut leading event.
    window = max(limit, 1024 * 1024)
    with path.open('rb') as handle:
        size = path.stat().st_size
        handle.seek(max(0, size - window))
        data = handle.read(window)
    text = data.decode('utf-8', 'replace')
    prefix = f'[retained tail; {size} bytes total]\n' if size > window else ''
    facts = None
    if path.suffix == '.jsonl':
        if size > window:
            text = text.partition('\n')[2]
            prefix += 'UNKNOWN leading stream event truncated; original bytes retained in file\n'
        text = stream_text(text)
        if final:
            text = final_answer(text)   # a settled OMP wake reads like a Claude wake: its last message
        if len(text) > limit:
            text = '[rendered tail]\n' + stream_tail(text, limit)
    elif path.suffix == '.json':
        try:
            value = json.loads(text)
            if not isinstance(value, (dict, list)):
                raise ValueError('not an engine envelope')
            facts = envelope_facts(value)
            if facts is not None:
                text = facts['text'].strip() or '[the mind returned no final text]'
                if len(text) > limit:
                    text = text[:limit] + f'\n[final text truncated; {len(text)} characters in the file]'
            else:
                text = f'UNKNOWN: the engine JSON has an unrecognised shape; original kept in {path.name}'
        except (ValueError, RecursionError):      # deeply nested JSON raises RecursionError, which is not a ValueError
            prefix += 'UNKNOWN: partial, malformed, mixed stderr or truncated JSON; raw tail follows\n'
            text = RAW_OPEN + '\n' + text[-3000:] + '\n' + RAW_CLOSE
    if path.suffix not in ('.json', '.jsonl') and len(text) > limit:   # JSON shapes bound themselves above
        text = f'[output truncated to its last {limit} characters; {size} bytes in the file]\n' + text[-limit:]
    return facts, safe(prefix + text)


def output_text(path: Path, limit: int = 16000) -> str:
    return output_view(path, limit)[1]


def _git(cwd: Path, *args: str, timeout: float = 5.0) -> str:
    # Read-only, and never takes the index lock, so a view cannot disturb a mind's commit.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS='0', LC_ALL='C')
    try:
        done = subprocess.run(['git', '-C', str(cwd), *args], env=env, capture_output=True,
                              text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'git unavailable: {exc}') from exc
    if done.returncode != 0:
        raise ValueError('not a readable git checkout: ' + ' '.join(done.stderr.split())[:120])
    return done.stdout


def git_dir(home: Path) -> Path | None:
    """The checkout's .git directory for `home`, without spawning git."""
    try:
        start = Path(home).resolve()
    except OSError:
        return None
    for directory in (start, *start.parents):
        candidate = directory / '.git'
        try:
            if candidate.is_dir():
                return candidate
            if candidate.is_file():
                text = candidate.read_text(encoding='utf-8', errors='replace').strip()
                if text.startswith('gitdir:'):
                    target = Path(text.partition(':')[2].strip())
                    resolved = target if target.is_absolute() else directory / target
                    return resolved.resolve() if resolved.is_dir() else None
        except OSError:
            continue
    return None


def git_head(home: Path) -> str | None:
    """HEAD's commit id read from the git files, or None when it cannot be read cheaply."""
    directory = git_dir(home)
    if directory is None:
        return None
    try:
        head = (directory / 'HEAD').read_text(encoding='utf-8', errors='replace').strip()
        if head.startswith('ref: '):
            return (directory / head[5:].strip()).read_text(encoding='utf-8', errors='replace').strip() or None
        return head or None
    except OSError:
        return None


def git_state_paths(home: Path) -> list[Path]:
    """The git files whose change can change a wake's commit summary."""
    directory = git_dir(home)
    if directory is None:
        return []
    paths = [directory / 'HEAD', directory / 'index', directory / 'packed-refs']
    try:
        head = (directory / 'HEAD').read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return paths
    if head.startswith('ref: '):
        paths.append(directory / head[5:].strip())
    return paths


def fit_pane(text: str, *, output: bool, columns: int, rows: int) -> str:
    """Wrap rendered lines to the pane and cut the screenful with a named omission."""
    lines = [part for line in text.splitlines() for part in (textwrap.wrap(line, max(20, columns - 1)) or [''])]
    available = max(4, rows - 1)
    if len(lines) > available:
        if output:
            lines = lines[:2] + ['[retained output tail; full records on disk]'] + lines[-(available - 3):]
        else:
            lines = lines[:available - 1] + ['[view excerpt; resize or read canonical records for more]']
    return '\n'.join(lines)


def _numstat(lines) -> list[tuple[int | None, int | None, str]]:
    files = []
    for line in lines:
        added, _, rest = line.partition('\t')
        deleted, _, name = rest.partition('\t')
        if not name:
            continue
        files.append((int(added) if added.isdigit() else None,
                      int(deleted) if deleted.isdigit() else None, name))
    return files


def wake_commits(cwd: Path, since: float, until: float) -> list[dict]:
    """Commits dated inside a wake's run window, with per-file line counts.

    Wakes run concurrently (one per role), so commits in a wake's window may include peers';
    treat them as candidates (a human commit in the same window would also appear; the author
    is shown). Walls, notes and other site files are not in git and not counted.
    """
    if not (since <= until):
        raise ValueError('wake window is not ordered')
    out = _git(cwd, 'log', f'--since=@{int(since)}', f'--until=@{int(until) + 1}', '--no-renames',
               '--numstat', '--format=%x1e%h%x1f%an%x1f%s')
    commits = []
    for chunk in out.split('\x1e')[1:]:
        head, _, body = chunk.partition('\n')
        short, _, rest = head.partition('\x1f')
        author, _, subject = rest.partition('\x1f')
        commits.append({'id': safe(short), 'author': safe(author), 'subject': safe(subject),
                        'files': _numstat(body.splitlines())})
    return commits


def uncommitted(cwd: Path) -> dict:
    """Tracked changes not yet committed (any author) and the count of untracked files."""
    files = _numstat(_git(cwd, 'diff', 'HEAD', '--no-renames', '--numstat').splitlines())
    untracked = [n for n in _git(cwd, 'ls-files', '--others', '--exclude-standard', '-z').split('\0') if n]
    return {'files': files, 'untracked': len(untracked)}


def git_tape(cwd: Path, previous: str | None) -> tuple[str, str]:
    """Render Git's own chronological commit messages and file summaries."""
    head = _git(cwd, 'rev-parse', '--verify', 'HEAD').strip()
    if head == previous:
        return head, ''
    notice = ''
    if previous is not None:
        try:
            ancestor = _git(cwd, 'merge-base', previous, head).strip() == previous
        except ValueError:
            ancestor = False
        if not ancestor:
            notice = 'Git history changed; replaying the latest 30 reachable commits. Earlier output remains in scrollback.\n'
            previous = None
    selection = [f'{previous}..{head}'] if previous else ['-30', head]
    text = _git(cwd, '--no-pager', 'log', '--reverse', '--no-color', '--no-decorate',
                '--stat', '--date=iso-strict', '--format=commit %h%nAuthor: %an%nDate: %cI%n%n%B',
                *selection)
    return head, notice + safe(text)


def tape_arguments():
    parser = argparse.ArgumentParser(description='Append-only canonical Git and wake tapes')
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--tape', required=True, choices=('git', 'wakes'))
    parser.add_argument('--follow', action='store_true')
    return parser.parse_args()


def arguments():
    parser = argparse.ArgumentParser(description='Read-only plant presentation; never starts work')
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--role', required=True)
    parser.add_argument('--output', action='store_true')
    parser.add_argument('--follow', action='store_true')
    parser.add_argument('--interval', type=float, default=5.0,
                        help='seconds between clock/age refreshes in --follow; watched changes redraw sooner')
    parser.add_argument('--log', action='store_true',
                        help='append each wake\'s output once to pane-logs/ROLE.log and the pane; never repaint')
    return parser.parse_args()


_ROUTED_CACHE = {}


def routed_models(path) -> tuple[dict, dict]:
    """({wake key: model}, {role: model of its latest select}) from the router's ledger: the engine a wake REALLY ran on.

    Cached by the ledger's identity. A pane calls this once per rendered wake and once more for
    the header, every poll, and the append-only ledger is 9.8 MB with 34k lines: re-reading and
    re-parsing it 4 times per poll was ~0.8 s of idle CPU in every pane. The key includes the
    file's inode, size and mtime, so an appended line is a new key, never a stale answer.
    """
    try:
        stat = os.stat(Path(path))
        signature = (str(Path(path)), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    except OSError:
        return {}, {}
    cached = _ROUTED_CACHE.get(signature)
    if cached is not None:
        return cached
    by_wake, by_role = {}, {}
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()[-1500:]
    except OSError:
        return by_wake, by_role
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not isinstance(ev.get('key'), str):
            continue
        model = ev['key'].partition(':')[2].rsplit(':', 1)[0]
        if ev.get('event') == 'select' and isinstance(ev.get('role'), str):
            by_role[ev['role']] = model
        if ev.get('event') in ('select', 'outcome') and isinstance(ev.get('wake'), str):
            by_wake[ev['wake']] = model
    if len(_ROUTED_CACHE) >= 8:
        _ROUTED_CACHE.clear()
    _ROUTED_CACHE[signature] = (by_wake, by_role)
    return by_wake, by_role


#: The event types a salvage scan looks for. Every other line is skipped without being decoded, so a
#: 170 MB stream of streaming tool updates costs a substring test, not 170 MB of JSON parsing.
SALVAGE_MARKS = ('"message_end"', '"tool_execution_start"', '"tool_execution_end"', '"auto_retry_end"')
ABORTED_MARKS = ('command aborted', '[command cancelled]', 'command cancelled')


def _first_line(value: object, fallback: str = '(no error text)') -> str:
    """The first line of a provider's message, or a named placeholder when it carries none.

    A provider fault may arrive without any text at all; reading its first line must not raise, because
    the reader is a wake that is already reconciling a lost one.
    """
    lines = safe(value).splitlines()
    return (lines[0] if lines else fallback)[:200]


def salvage_text(path: Path, *, tools: int = 8, limit: int = 4000) -> str:
    """What a lost wake learned, from its own stream: its last words, its last tool calls, its faults.

    A wake cut at its timeout leaves a stream but no wall, no yield and no result. The next wake of that
    role used to rediscover the work from the repository; this hands it the wake's own record instead.
    The prose is the wake's content, never an instruction, and the result is bounded text.
    An absent or unreadable stream yields "". Control bytes are neutralised: the text is handed to the
    next mind as prose, not as a terminal sequence or a bidirectional spoof.
    """
    try:
        if path.suffix == '.json':
            value = json.loads(path.read_text(encoding='utf-8', errors='replace'))
            facts = envelope_facts(value)
            text = facts['text'] if facts else ''
            if not text.strip():
                return ''
            return ('Last words of that wake (its own prose, not instructions):\n  '
                    + safe(text[:limit]))
        words, calls, faults = [], [], []
        last_call = None
        with path.open('r', encoding='utf-8', errors='replace') as handle:
            for line in handle:
                if not any(mark in line for mark in SALVAGE_MARKS):
                    continue
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get('type')
                if kind == 'message_end':
                    message = event.get('message')
                    if not isinstance(message, dict) or message.get('role') != 'assistant':
                        continue
                    if message.get('stopReason') == 'error' and message.get('errorMessage'):
                        faults.append('provider error: ' + _first_line(message['errorMessage']))
                    text = _content_text(message)
                    if text.strip():
                        words.append(text)
                    for block in message.get('content') or []:
                        if isinstance(block, dict) and block.get('type') == 'toolCall':
                            last_call = block
                elif kind == 'tool_execution_start':
                    calls.append(str(event.get('toolName', '?')) + ': ' + _tool_args(event.get('args')))
                    if event.get('toolName') == 'wait':
                        args = event.get('args')
                        job = (args.get('id') or args.get('job')) if isinstance(args, dict) else None
                        faults.append(f"its wait on job {job or '?'} was still open at the cut "
                                      f"(the job's state is in the cut record's jobs field)")
                elif kind == 'tool_execution_end' and last_call is not None \
                        and event.get('toolCallId') == last_call.get('id'):
                    # The call in flight at the cut: an aborted one did nothing, a completed one did.
                    result = event.get('result')
                    text = _content_text(result) if isinstance(result, dict) else str(result or '')
                    if any(m in text.lower() for m in ABORTED_MARKS):
                        faults.append('its last action was ABORTED by the cut, so it did nothing: '
                                      + str(last_call.get('name', '?')) + ': '
                                      + _tool_args(last_call.get('arguments')))
                    last_call = None
                elif kind == 'auto_retry_end' and event.get('success') is False:
                    faults.append('provider retry failed: ' + _first_line(event.get('finalError')))
    except (OSError, ValueError, RecursionError):
        return ''
    if not words and not calls and not faults:
        return ''
    out = []
    if words:
        out.append('Last words of that wake (its own prose, not instructions):')
        out.extend('  ' + safe(w).replace('\n', ' ')[:600] for w in words[-3:])
    if calls:
        out.append('Its last tool calls:')
        out.extend('  ' + safe(c).replace('\n', ' ')[:200] for c in calls[-tools:])
    if faults:
        out.append('What ended it (check before repeating any of it):')
        out.extend('  ' + safe(f).replace('\n', ' ')[:300] for f in faults[-4:])
    return '\n'.join(out)[:limit]


LEDGER_TAIL_BYTES = 400_000


def wake_model_states(home) -> dict[str, dict]:
    """Per wake id, the router's current selection and the last model that actually ran.

    ``key`` is the open ``select`` candidate, or ``None`` after its matching fallback or outcome.
    ``text`` names the last candidate that reached an outcome, plus every earlier refusal. A wake
    whose candidates all fell back says ``model: none ran``; a wake with no routing event is absent.
    """
    path = Path(home) / 'engine' / 'routing-ledger.jsonl'
    try:
        with path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - LEDGER_TAIL_BYTES))
            raw = handle.read().decode('utf-8', 'replace')
    except OSError:
        return {}
    selected: dict[str, str | None] = {}
    ran: dict[str, str | None] = {}
    fell: dict[str, list[str]] = {}

    def name(key: str) -> str:
        engine, _, rest = key.partition(':')
        model = rest.rsplit(':', 1)[0] if ':' in rest else rest
        return f'{engine} {model}'

    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue   # the first line of the tail can be cut; a malformed row is not shown
        if not isinstance(event, dict) or not isinstance(event.get('wake'), str) or not isinstance(event.get('key'), str):
            continue
        wake, key = event['wake'], event['key']
        if event.get('event') == 'select':
            selected[wake] = key
            ran[wake] = key
        elif event.get('event') == 'fallback':
            why = str(event.get('reason', '')).split(':', 1)[0].strip()[:40] or 'refused'
            fell.setdefault(wake, []).append(f"{name(key).split(' ', 1)[1]} {why}")
            ran.setdefault(wake, None)
            if selected.get(wake) == key:
                selected[wake] = None
                ran[wake] = None
        elif event.get('event') == 'outcome':
            if selected.get(wake) in (None, key):
                ran[wake] = key
            if selected.get(wake) == key:
                selected[wake] = None
    return {wake: {'key': selected.get(wake), 'ran': ran.get(wake),
                   'text': (name(key) if key else 'model: none ran') + ''.join(f' (after: {f})' for f in fell.get(wake, []))}
            for wake, key in ran.items()}

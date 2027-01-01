"""Literal adapters for engine account evidence: registry JSON, bounded OMP usage
reads and read-only OMP credential metadata.

Only decoded, validated values leave this module. Credential values, OAuth
tokens, emails, account ids and org names are never selected or returned; the
credential store is read for id/provider/type/disabled/block columns only.
Raw provider output is never placed in public errors; stderr is returned to the
caller for private evidence only.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone

PROVIDERS = ('opencode-go', 'openai-codex', 'minimax-code', 'subq', 'sensenova', 'runcomputer', 'tokenrouter')
REGISTRY_STATES = ('configured', 'validated_but_not_configured')
ALIAS = re.compile(r'[a-z][a-z0-9-]{0,31}')
USAGE_TIMEOUT = 60
OUTPUT_LIMIT = 4 * 1024 * 1024
STDERR_LIMIT = 4096
STORE_DEFAULT = 'omp-recovery/agent'
AUTH_SCHEMA_VERSION = 8


HEARTBEAT_PREFIX = b'{"type":"tool_execution_update"'
THINKING_PREFIX = b'{"type":"message_update","assistantMessageEvent":{"type":"thinking_'
"""Reasoning-stream events (thinking_start, thinking_delta, thinking_end). A model thinking without
acting is not progress (health wake 1794674035779401832 streamed ~32k of these for 14 min past its
soft deadline, then hit the hard cap). The block markers must match too: pub wake 1794722288504192628
was carried 35 min to the hard cap on thinking_start/thinking_end lines, which the delta-only prefix let through."""

RPC_MAX_FRAME_BYTES = 1024 * 1024
RPC_MAX_REASSEMBLED_BYTES = 64 * 1024 * 1024
RPC_CHUNK_PAYLOAD_BYTES = 256 * 1024


class RpcFrameDecoder:
    """Decode newline-delimited omp RPC frames, negotiating v2 chunk reassembly.

    One input line yields at most one complete frame (``None`` for a chunk that is
    not the last). Malformed lines and broken chunk sequences are dropped, never
    guessed at: a frame that cannot be decoded is UNKNOWN, not a silent default.
    """

    def __init__(self) -> None:
        self._pending: dict | None = None
        self._chunks: list[bytes] = []
        self._next_index = 0
        self._received = 0

    def push(self, line: str) -> dict | None:
        try:
            value = json.loads(line)
        except (TypeError, ValueError):
            self._pending = None
            self._chunks = []
            return None
        if not isinstance(value, dict):
            self._pending = None
            self._chunks = []
            return None
        if value.get("type") != "rpc_chunk":
            if self._pending is not None:
                self._pending = None
                self._chunks = []
                return None
            return value
        chunk_id = value.get("chunkId")
        index = value.get("index")
        count = value.get("count")
        byte_length = value.get("byteLength")
        data = value.get("data")
        max_chunks = (RPC_MAX_REASSEMBLED_BYTES + RPC_CHUNK_PAYLOAD_BYTES - 1) // RPC_CHUNK_PAYLOAD_BYTES
        if (not isinstance(chunk_id, str) or not chunk_id or len(chunk_id) > 128
                or type(index) is not int or type(count) is not int or type(byte_length) is not int
                or index < 0 or count < 2 or count > max_chunks or index >= count
                or byte_length < RPC_MAX_FRAME_BYTES or byte_length > RPC_MAX_REASSEMBLED_BYTES
                or not isinstance(data, str) or not data):
            self._pending = None
            self._chunks = []
            return None
        try:
            raw = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            self._pending = None
            self._chunks = []
            return None
        if base64.b64encode(raw).decode("ascii") != data or len(raw) > RPC_CHUNK_PAYLOAD_BYTES:
            self._pending = None
            self._chunks = []
            return None
        if self._pending is None:
            if index != 0:
                return None
            self._pending = {"chunkId": chunk_id, "count": count, "byteLength": byte_length}
            self._chunks = []
            self._next_index = 0
            self._received = 0
        elif (self._pending["chunkId"] != chunk_id or self._pending["count"] != count
              or self._pending["byteLength"] != byte_length or self._next_index != index):
            self._pending = None
            self._chunks = []
            return None
        self._chunks.append(raw)
        self._received += len(raw)
        self._next_index += 1
        if self._received > self._pending["byteLength"]:
            self._pending = None
            self._chunks = []
            return None
        if self._next_index < self._pending["count"]:
            return None
        if self._received != self._pending["byteLength"]:
            self._pending = None
            self._chunks = []
            return None
        payload = b"".join(self._chunks)
        self._pending = None
        self._chunks = []
        try:
            frame = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return frame if isinstance(frame, dict) else None


JOB_COUNTERS = ('toolCount', 'requests', 'tokens')
"""Counters that show the async job behind a heartbeat is still doing work. Wall-clock fields
(``durationMs``, ``totalDurationMs``) are not counters: they advance while a job is frozen."""


def job_advanced(line, jobs):
    """Record the async-job counters in one heartbeat ``line``; return True if a job advanced.

    ``jobs`` is the caller's state across reads, keyed by job id. A line that repeats the same
    counters advances nothing. A line with no ``progress`` entries (a plain ``wait`` ping carries
    only job ids and durations) advances nothing either.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return False
    partial = row.get('partialResult') if isinstance(row, dict) else None
    details = partial.get('details') if isinstance(partial, dict) else None
    entries = details.get('progress') if isinstance(details, dict) else None
    if not isinstance(entries, list):
        return False
    advanced = False
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        key = entry.get('id') if isinstance(entry.get('id'), str) else index
        values = tuple(entry.get(name) if type(entry.get(name)) is int else None
                       for name in JOB_COUNTERS)
        previous = jobs.get(key)
        jobs[key] = values
        if previous is not None and any(
                now is not None and before is not None and now > before
                for now, before in zip(values, previous)):
            advanced = True
    return advanced


EXEC_END_PREFIX = b'{"type":"tool_execution_end"'
MESSAGE_PREFIX = b'{"type":"message_'
ASYNC_RESULT_MARKER = b'"customType":"async-result"'
CONTROL_ENVELOPE_PREFIXES = (
    b'{"type":"agent_start"', b'{"type":"turn_start"', b'{"type":"message_start"',
    b'{"type":"auto_retry_start"', b'{"type":"agent_end"',
)
"""OMP envelopes that announce or close a turn/retry without provider work.

``message_start`` is written optimistically before the provider answers (see
``engine_omp.saw_provider_output``), ``auto_retry_start`` opens a retry after a failed
attempt, and the rest are turn boundaries. Counting them reset the silence clock on a
provider stall: the 2026-12-20 07:11Z tokenrouter wakes streamed thinking, hit omp's
300 s stream watchdog, then wrote message_end/turn_end/auto_retry_start/message_start;
that retry hung and the engine held its slot to the 1800 s soft deadline instead of
cutting at the 600 s stall bound.
"""
ERROR_ENVELOPE_PREFIXES = (b'{"type":"message_end"', b'{"type":"turn_end"')
ERROR_ENVELOPE_MARKERS = (b'"stopReason":"error"', b'"stopReason":"aborted"',
                          b'"errorMessage":"')


def _envelope_without_progress(line: bytes) -> bool:
    if line.startswith(CONTROL_ENVELOPE_PREFIXES):
        return True
    return (line.startswith(ERROR_ENVELOPE_PREFIXES)
            and any(marker in line for marker in ERROR_ENVELOPE_MARKERS))


def _record_jobs(entries, states, id_key, default_status=None):
    """Record ``status`` (or ``default_status``) per job entry into ``states``."""
    if not isinstance(entries, list):
        return
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get(id_key), str):
            status = entry.get('status')
            states[entry[id_key]] = status if isinstance(status, str) else default_status


def job_states(line, states):
    """Record each job's status from one engine line into ``states``.

    ``states`` is the caller's per-read dict, keyed by job id. A ``wait`` tool reports its live
    jobs under ``partialResult.details.jobs`` with a ``status``. Unlike ``progress`` counters,
    that status is authoritative at the boundary and does not depend on an OS parent-pid link:
    a harness-backgrounded bash job is not a live descendant of the engine, yet still reports
    ``status=running``. The caller times out its own read of that state when heartbeats stop, so
    a backgrounded job defers the cut while live but cannot pin the engine (genome 2026-11-17
    19:04Z silent-wait cut).

    A completion is reported in two later line shapes, and both must clear a
    running claim or ``awaiting_job`` defers a silent-engine cut on a finished
    job: a ``tool_execution_end`` line carries the wait's final snapshot under
    ``result.details.jobs`` (checks/wake-waste.py reads the same shape offline;
    2026-12-15 rust-plan bg_5 completed there), and an ``async-result`` custom
    message delivers a finished job under ``message.details.jobs[].jobId`` with
    no status field, so it records ``completed`` (genome 2026-12-15 bg_5: the
    notice was the only completion its stream recorded). An end line may still
    list another job as running; that entry stays running.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return
    if not isinstance(row, dict):
        return
    kind = row.get('type')
    if kind == 'tool_execution_update':
        partial = row.get('partialResult')
        details = partial.get('details') if isinstance(partial, dict) else None
        key, default = 'id', None
    elif kind == 'tool_execution_end':
        result = row.get('result')
        details = result.get('details') if isinstance(result, dict) else None
        key, default = 'id', None
    elif kind in ('message_start', 'message_end'):
        message = row.get('message')
        if not isinstance(message, dict) or message.get('customType') != 'async-result':
            return
        details = message.get('details')
        key, default = 'jobId', 'completed'
    else:
        return
    entries = details.get('jobs') if isinstance(details, dict) else None
    _record_jobs(entries, states, key, default)


TOOL_START_PREFIX = b'{"type":"tool_execution_start"'
REPEAT_WINDOW = 60
REPEAT_KEYS = 3
REPEAT_LONG_TAIL = 6
REPEAT_RUN = 8
"""Consecutive identical tool calls that flag a loop before the window is full.

Two single-call loops (2026-12-19 rust-plan, same ``sed -i`` 134x; 2026-12-20 genome,
same bash call 56x) each waited out the 60-call window before the flag started the
120 s loop-stall cut. An exact run of ``REPEAT_RUN`` calls is already a loop, before or
after the window fills; a call with a new key still breaks it and counts as progress again.

Lowered from 20 to 8 on 2026-12-24: all 8 loop cuts since 2026-12-17 were inkling-2-mini
degenerate reads (measured in SITE_HOME/analysis/20261224-field-review-tool-loops.md), and
the 6 exact-run cuts averaged ~247 s from loop start to cut at REPEAT_RUN=20 (the other
2 were alternating-cycle loops). A scan of the 150
newest retained wake streams (92 MB, ~3 days) found no non-looping wake with a consecutive
identical run above 3, so 8 keeps more than a 2x margin above observed ordinary repetition
and cuts ~12 calls / ~80 s earlier per loop. (150 streams bounds, not proves, the
false-positive absence.)
"""
"""A loop is the last ``REPEAT_WINDOW`` tool calls using at most ``REPEAT_KEYS`` distinct calls.

The docs wake wake-docs-1795832242184929454 (2026-11-28) alternated two bash calls (``git status``
and a ``grep`` over docs/) for most of its 2816 s, and its output kept growing, so the idle gap
never cut it. A window of identical calls is not enough: the loop alternated. A working wake issues
many distinct calls (edits, reads, different commands), so a full window with few distinct calls
reads as a loop. Output while the window is looping is not progress.

The long-tail rule allows ``REPEAT_LONG_TAIL`` distinct calls, more than a short cycle's
``REPEAT_KEYS``: a loop drifting between a handful of variants (a signal read, with and without a
trailing ``ls``, beside clock-varying ``find``) stays above 3 for a while. Measured on the stored
streams: with 6 the 2026-12-19 health hard cap flags at call 107 instead of 122 (37.4% of its
bytes suppressed as fake progress, up from 31.7%), and it adds no stream the 3-distinct rule
missed among the 1,884 long streams replayed (all flagged streams are engine timeouts or one
exit 1, none a producing wake).
"""

_ISO_DATETIME = re.compile(
    r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?')
_ISO_DATE = re.compile(r'\b\d{4}-\d{2}-\d{2}\b')
_CLOCK_TIME = re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\b')


def tool_call_outcomes(stream):
    """Yield ``(model, tool, outcome)`` for each finished tool call in an OMP wake stream.

    ``outcome`` is ``"rejected"`` when the harness refused the arguments before running the
    tool, ``"skipped"`` when the harness did not run it because a queued background completion
    was handled first (``wait`` returns this instead of waiting; not a model mistake),
    ``"failed"`` when the tool ran and reported an error, else ``"ok"``. Lines that do not
    decode are skipped: a stream still being written ends in a partial line.
    """
    model = None
    with open(stream, "rb") as handle:
        for line in handle:
            if not line.startswith((b'{"type":"message_end"', b'{"type":"tool_execution_end"')):
                continue
            try:
                event = json.loads(line)
                if event["type"] == "message_end":
                    model = event["message"].get("model") or model
                    continue
                content = (event.get("result") or {}).get("content") or []
                first = str(content[0].get("text") or "") if content else ""
                if not event.get("isError"):
                    outcome = "ok"
                elif first.startswith("Validation failed"):
                    outcome = "rejected"
                elif first.startswith("Skipped due to a queued background completion"):
                    outcome = "skipped"
                else:
                    outcome = "failed"
                yield model, str(event["toolName"]), outcome
            except (ValueError, KeyError, TypeError, AttributeError):
                continue


def _loop_key(row):
    """The repeat key for one tool call, with clock tokens redacted.

    A polling loop that puts the minute in its command (health wake 2026-12-19 16:18Z: 75
    ``find ... -newermt "<date HH:MM>"`` beside a repeated signal read) changes its arguments
    every call, so a strict key saw every call as new work. Redacting absolute dates and clock
    times makes clock-varying polling collapse onto the same key; the command's other bytes
    still have to repeat.
    """
    key = json.dumps([row.get('toolName'), row.get('args')], sort_keys=True, default=str)
    key = _ISO_DATETIME.sub('<time>', key)
    key = _ISO_DATE.sub('<date>', key)
    return _CLOCK_TIME.sub('<time>', key)


def note_tool_call(line, repeat):
    """Record one tool call in ``repeat`` and update the loop verdict.

    The call's ``toolCallId`` is left out of the key: each call gets a fresh id, so a loop only
    shows as repetition in the tool name and its arguments.

    Two rules, because a loop is not always the same calls in the last window:

    * a short cycle: the window is full and the calls it holds are one pattern of at most
      ``REPEAT_KEYS`` calls repeated start to finish (``ABA``/``AAB`` counted 0.48 of turns for a
      health wake re-running one probe 38x; the fix-verify loop reads ``sed -n``, ``grep``,
      ``sed -n``, ``grep``, ...). Counting distinct calls missed it: such a window holds a dozen
      near-identical commands, so it read as varied work.
    * the long tail of near-repeats: at most ``REPEAT_LONG_TAIL`` distinct calls in the whole
      window, which catches a loop whose commands slowly accumulate one more id or path.

    Once looping, it stays looping until a call that is neither in the repeating pattern nor in
    the window's set arrives: a wake stuck in a loop does not get its time back by issuing one
    more variation of the same command.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return
    if not isinstance(row, dict):
        return
    key = _loop_key(row)
    window = repeat.setdefault('window', [])
    window.append(key)
    del window[:-REPEAT_WINDOW]
    if repeat.get('looping'):
        # Only a call outside the loop's own set is new work; one more variation of the same
        # command keeps the verdict, so a loop cannot buy progress by re-issuing itself.
        if key in repeat.get('loop_keys', ()):
            return
        repeat['looping'] = False
        repeat.pop('loop_keys', None)
        return
    if len(window) >= REPEAT_RUN and len(set(window[-REPEAT_RUN:])) == 1:
        # An exact run of one call does not need a full 60-call window to read as a loop,
        # and it stays a loop after the window fills: the genome wake 2026-12-20 16:47Z had
        # 27 consecutive identical bash calls at calls 72-98 but the run check was only
        # evaluated while the window was still filling, so it burned to the 2100 s hard cap.
        repeat['looping'] = True
        repeat['loop_keys'] = (key,)
        return
    if len(window) < REPEAT_WINDOW:
        return
    keys = _cycle(window)
    if not keys:
        # A window holding only a few distinct calls is a loop even when their order is not a
        # short repeating cycle (long-tail accumulation). This was dropped in 58eac3dde when the
        # cycle rule landed although the docstring kept claiming it. The trigger must itself be
        # a call the window already holds: a brand-new key is new work, and latching on it (at
        # 4 distinct of 6) would hand the loop back after one break (test_a_loop_stays_a_loop_...).
        distinct = set(window)
        if len(distinct) <= REPEAT_LONG_TAIL and window.count(key) > 1:
            keys = distinct
    if keys:
        repeat['looping'] = True
        repeat['loop_keys'] = tuple(sorted(keys))


def tool_loop_summary(stream):
    """Replay the loop detector over a stored stream: ``(calls, most_repeated, flagged_at)``.

    ``calls`` is the number of tool calls in the stream, ``most_repeated`` how many share the
    most frequent repeat key, and ``flagged_at`` the 1-based call index where the detector
    first set its loop flag (None when the replay never flags). ``wake-waste`` uses this so a
    tool-loop cut names the loop's size and start without opening the transcript. Returns None
    when the stream is unreadable or holds no tool call.
    """
    repeat, counts = {}, {}
    calls = 0
    flagged_at = None
    try:
        with open(stream, "rb") as handle:
            for line in handle:
                if not line.startswith(TOOL_START_PREFIX):
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(row, dict):
                    continue
                calls += 1
                key = _loop_key(row)
                counts[key] = counts.get(key, 0) + 1
                note_tool_call(line, repeat)
                if flagged_at is None and repeat.get("looping"):
                    flagged_at = calls
    except OSError:
        return None
    if not calls:
        return None
    return calls, max(counts.values()), flagged_at


def _cycle(window):
    """The keys of the repeating cycle the window ends in, or None.

    Tries each period p up to ``REPEAT_KEYS`` and keeps the one that repeats longest: at least
    ``REPEAT_WINDOW // 2`` calls must agree with it, so a window that is an exact repeat of p
    calls qualifies in full, and a loop that has run for a while is still seen when its last few
    calls drifted to one more variation of the same command.
    """
    best, best_span = None, 0
    for period in range(1, REPEAT_KEYS + 1):
        span = 0
        for i in range(len(window) - 1 - period, -1, -1):
            if window[i] != window[i + period]:
                break
            span += 1
        if span >= REPEAT_WINDOW // 2 and span > best_span:
            best, best_span = set(window[-period:]), span
    return best


def progress_bytes(data, jobs=None, states=None, repeat=None):
    """Split engine output bytes into (progress bytes, bytes consumed).

    Only complete lines count: the consumed figure stops at the last newline, so a
    half-written line is picked up on the next read. Heartbeat lines (``HEARTBEAT_PREFIX``)
    re-report a running wait tool and are not progress; reasoning deltas (``THINKING_PREFIX``)
    are not progress either, so a model that only thinks cannot extend a wake past its deadline.
    Turn/retry control envelopes and error/aborted turn ends are not progress either (see
    ``CONTROL_ENVELOPE_PREFIXES``): a provider-stall retry must not reset the silence clock.

    A heartbeat is not automatically silence, though. When ``jobs`` is passed (the caller keeps
    the dict across reads), a heartbeat whose async job advanced its ``JOB_COUNTERS`` counts as
    progress: the wait is on a subagent that is demonstrably working, not on a frozen one. A
    repeated frozen job still advances nothing, and a plain ``wait`` ping still counts nothing.
    A second dict, ``states``, records the ``status`` of jobs in ``details.jobs``: heartbeats
    set it, and a later ``tool_execution_end`` snapshot or ``async-result`` notice clears a
    finished job to ``completed``/``failed``. A consumer defers a silent-wait cut while a job
    still reports ``running`` even when that job is not an OS descendant of the engine,
    expiring the claim when heartbeats stop.
    """
    end = data.rfind(b'\n')
    if end < 0:
        return 0, 0
    progress = 0
    for line in data[:end + 1].splitlines(keepends=True):
        if repeat is not None and line.startswith(TOOL_START_PREFIX):
            note_tool_call(line, repeat)
        looping = repeat is not None and repeat.get('looping', False)
        if states is not None and (line.startswith(EXEC_END_PREFIX)
                                   or (line.startswith(MESSAGE_PREFIX)
                                       and ASYNC_RESULT_MARKER in line)):
            job_states(line, states)
        if (not line.startswith((HEARTBEAT_PREFIX, THINKING_PREFIX))
                and not _envelope_without_progress(line)):
            if not looping:
                progress += len(line)
        elif line.startswith(HEARTBEAT_PREFIX):
            if states is not None:
                job_states(line, states)
            if jobs is not None and job_advanced(line, jobs):
                progress += len(line)
    return progress, end + 1


BACKGROUND_NOTICE = re.compile(rb'Backgrounded as job ([A-Za-z0-9_]+)')
"""The bash tool's notice that a command outlived its foreground window. Its job result is delivered
as a follow-up only while the engine process lives, so a one-shot wake engine that ends its reply on
this notice never receives the output (operator wake 1794888664164281312 ended on ``bg_1`` and exited
86 s before the job finished; the wake settled ``unknown (engine exit 0 without a yield)``)."""


def background_left_running(stream):
    """The job id the run's last tool result backgrounded, else None.

    ``pending`` is the last ``Backgrounded as job <id>`` notice in the stream, cleared by any later
    user or tool-result message: that message is the job's completion follow-up, or at least proof
    that the turn continued past the backgrounding call. Assistant text is ignored because a model
    that quotes the notice has not received the job. An ``agent_end`` envelope repeats the whole
    transcript, so only ``message_*`` events are read.
    """
    pending = None
    try:
        handle = open(stream, 'rb')
    except OSError:
        return None
    with handle:
        for line in handle:
            if not line.startswith(b'{"type":"message_'):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            message = row.get('message') if isinstance(row, dict) else None
            if not isinstance(message, dict) or message.get('role') not in ('user', 'toolResult'):
                continue
            match = BACKGROUND_NOTICE.search(line) if message.get('role') == 'toolResult' else None
            pending = match.group(1).decode('ascii', 'replace') if match else None
    return pending


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _store_path(value):
    if not isinstance(value, str) or not value or Path(value).is_absolute() or '..' in Path(value).parts:
        raise ValueError('invalid engine credential store path')
    return value


def load_registry(home):
    """Return (default_store, {alias: entry}) from home/engine/accounts.json.

    A store is an OMP agent directory relative to home. Each account reads quota
    through its own store, so a second credential for one provider needs its own
    store to be attributable; accounts without one use the default store.

    A configured account names the credential it owns with ``credential_id``, or
    leaves it out to follow whichever credential the store currently holds for
    its provider. The id is a hint, not the credential's identity: a later login
    writes a new row, so an account whose id is gone follows the store's
    remaining credential for that provider instead of reporting a stale
    reference forever.
    """
    path = home / 'engine' / 'accounts.json'
    if path.is_symlink() or not path.is_file():
        raise ValueError('engine account registry unavailable')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('accounts'), dict):
        raise ValueError('invalid engine account registry')
    default = _store_path(value.get('store', STORE_DEFAULT))
    accounts, credentials, claims = {}, set(), set()
    for alias, row in value['accounts'].items():
        if not isinstance(alias, str) or not ALIAS.fullmatch(alias) or not isinstance(row, dict):
            raise ValueError('invalid engine account entry')
        provider, state, credential = row.get('provider'), row.get('state'), row.get('credential_id')
        if provider not in PROVIDERS or state not in REGISTRY_STATES:
            raise ValueError('invalid engine account entry')
        store = _store_path(row['store']) if 'store' in row else default
        if state == 'configured':
            if credential is not None:
                if type(credential) is not int or credential <= 0 or (store, credential) in credentials:
                    raise ValueError('configured account needs one unique credential reference per store')
                credentials.add((store, credential))
            elif (store, provider) in claims:
                raise ValueError('configured account needs one unique credential reference per store')
            else:
                claims.add((store, provider))
        elif credential is not None:
            raise ValueError('unconfigured account must not reference a credential')
        for key in ('entitlement', 'evidence', 'evidence_at'):
            if row.get(key) is not None and not isinstance(row.get(key), str):
                raise ValueError('invalid engine account note')
        accounts[alias] = {
            'provider': provider,
            'state': state,
            'store': store,
            'credential_id': credential,
            'entitlement': row.get('entitlement'),
            'evidence': row.get('evidence'),
            'evidence_at': row.get('evidence_at'),
        }
    return default, accounts


def credential_store(directory):
    """Return ({credential_id: {provider, type, disabled}}, {credential_id: [blocks]}).

    Reads only metadata columns in read-only mode. The OMP auth schema is pinned to
    version 8 (observed on omp/18.4.4); any other version is refused rather than guessed.

    ``agent.db`` may be a symlink into the shared OMP agent store: the plant's
    engine store is one file of the default client, so a login or logout there is
    the same fact this store reports. SQLite resolves the link, so the write-ahead
    log stays a single file beside the real database.
    """
    db = directory / 'agent.db'
    if not db.is_file():
        raise ValueError('credential store unavailable')
    try:
        con = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    except sqlite3.Error:
        raise ValueError('credential store unreadable') from None
    try:
        if con.execute('select version from auth_schema_version where id = 1').fetchall() != [(AUTH_SCHEMA_VERSION,)]:
            raise ValueError('unsupported credential store schema')
        credentials = {}
        for cid, provider, kind, cause in con.execute(
                'select id, provider, credential_type, disabled_cause from auth_credentials'):
            credentials[cid] = {'provider': provider, 'type': kind, 'disabled': bool(cause)}
        blocks = {}
        for cid, scope, until in con.execute(
                'select credential_id, block_scope, blocked_until_ms from auth_credential_blocks'):
            blocks.setdefault(cid, []).append({'scope': scope, 'blocked_until_ms': until})
        return credentials, blocks
    except sqlite3.Error:
        raise ValueError('credential store unreadable') from None
    finally:
        con.close()


def _kill(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def _run(argv, env, timeout):
    """Run argv in its own session with bounded, file-backed output."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill(process)
            return None, b'', b'', 'timeout'
        if process.poll() is None:
            _kill(process)
        out.seek(0)
        err.seek(0)
        data = out.read(OUTPUT_LIMIT + 1)
        if len(data) > OUTPUT_LIMIT:
            return process.returncode, b'', b'', 'output-bound'
        return process.returncode, data, err.read(STDERR_LIMIT), None


def _window(limit):
    row = {'id': None, 'window_id': None, 'label': None, 'remaining_fraction': None,
           'reset_ms': None, 'duration_ms': None, 'provider_status': None, 'problem': None}
    if not isinstance(limit, dict):
        row['problem'] = 'malformed limit'
        return row
    row['id'] = limit['id'] if type(limit.get('id')) is str else None
    row['provider_status'] = limit['status'] if type(limit.get('status')) is str else None
    scope, window, amount = limit.get('scope'), limit.get('window'), limit.get('amount')
    if not isinstance(scope, dict) or not isinstance(window, dict) or not isinstance(amount, dict):
        row['problem'] = 'partial window'
        return row
    row['window_id'] = window['id'] if type(window.get('id')) is str else None
    row['label'] = window['label'] if type(window.get('label')) is str else None
    reset = window.get('resetsAt')
    row['reset_ms'] = reset if _finite(reset) and reset > 0 else None
    duration = window.get('durationMs')
    row['duration_ms'] = duration if _finite(duration) and duration > 0 else None
    remaining = amount.get('remainingFraction')
    if amount.get('unit') != 'percent':
        row['problem'] = 'unsupported unit'
    elif not _finite(remaining) or not 0 <= remaining <= 1:
        row['problem'] = 'invalid remaining fraction'
    else:
        row['remaining_fraction'] = float(remaining)
    if row['id'] is None or row['window_id'] is None or row['reset_ms'] is None:
        row['problem'] = row['problem'] or 'incomplete window identity'
    return row


def _report(row):
    if not isinstance(row, dict) or type(row.get('provider')) is not str or not _finite(row.get('fetchedAt')) or row['fetchedAt'] <= 0:
        return {'provider': None, 'fetched_ms': None, 'problem': 'malformed report', 'windows': []}
    limits = row.get('limits')
    if not isinstance(limits, list):
        return {'provider': row['provider'], 'fetched_ms': row['fetchedAt'], 'problem': 'limits missing', 'windows': []}
    return {'provider': row['provider'], 'fetched_ms': row['fetchedAt'], 'problem': None,
            'windows': [_window(limit) for limit in limits]}


def _counts(rows):
    if not isinstance(rows, list):
        raise ValueError('malformed usage output')
    counts = {}
    for row in rows:
        name = row.get('provider') if isinstance(row, dict) and type(row.get('provider')) is str else '?'
        counts[name] = counts.get(name, 0) + 1
    return counts


def usage(store_dir, omp='omp'):
    """Read `omp usage --json` against one credential store. Never raises for provider faults.

    Returns {'error': None|class, 'generated_ms', 'reports', 'without_usage', 'disabled', 'stderr'}.
    """
    env = dict(os.environ, PI_CODING_AGENT_DIR=str(store_dir))
    executable = shutil.which(omp, path=env.get('PATH'))
    result = {'error': None, 'generated_ms': None, 'reports': [], 'without_usage': {}, 'disabled': {}, 'stderr': ''}
    if not executable:
        result['error'] = 'executable-unavailable'
        return result
    code, data, err, failure = _run([executable, 'usage', '--json', '--no-extensions'], env, USAGE_TIMEOUT)
    result['stderr'] = err.decode('utf-8', 'replace') if isinstance(err, bytes) else ''
    if failure:
        result['error'] = failure
        return result
    if code:
        result['error'] = 'exit-' + str(code)
        return result
    try:
        value = json.loads(data.decode('utf-8'))
        if not isinstance(value, dict) or not _finite(value.get('generatedAt')) or not isinstance(value.get('reports'), list):
            raise ValueError('malformed usage output')
        result['generated_ms'] = value['generatedAt']
        result['reports'] = [_report(row) for row in value['reports']]
        result['without_usage'] = _counts(value.get('accountsWithoutUsage', []))
        result['disabled'] = _counts(value.get('disabledCredentials', []))
    except (ValueError, UnicodeDecodeError, TypeError, AttributeError):
        result['error'] = 'malformed-json'
        result['reports'] = []
    return result


def last_good_samples(path):
    """Return ({alias: {fetched_ms, windows}}, error) from engine/last-good.json.

    A malformed file or entry is reported so the caller refuses to overwrite it.
    """
    if not path.exists():
        return {}, None
    if path.is_symlink() or not path.is_file():
        return {}, 'last-good file is not a regular file'
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, UnicodeDecodeError):
        return {}, 'last-good file malformed'
    if not isinstance(value, dict) or value.get('version') != 1 or not isinstance(value.get('accounts'), dict):
        return {}, 'last-good file malformed'
    samples, bad = {}, False
    for alias, sample in value['accounts'].items():
        if isinstance(sample, dict) and _finite(sample.get('fetched_ms')) and isinstance(sample.get('windows'), list):
            samples[alias] = sample
        else:
            bad = True
    return samples, 'last-good file has malformed entries' if bad else None


ROUTERAI_TURN_PREFIX = 'omp:routerai/'


def decode_routerai_credits(body):
    """The `credits` balance from a RouterAI GET /api/v1/credits body (raw bytes).

    Raises ValueError only when the field is missing or not a finite number. A negative
    balance is a real reading (overdrawn/empty), not a decode error: callers treat it as
    unfunded."""
    value = json.loads(body.decode('utf-8'))
    credits = value['data']['credits']
    if type(credits) not in (int, float) or not math.isfinite(credits):
        raise ValueError('credits field missing or not a finite number')
    return float(credits)


def routerai_outcome_epoch(row):
    """Epoch seconds of an outcome row for an omp:routerai/* candidate, else None."""
    if not isinstance(row, dict) or row.get('event') != 'outcome':
        return None
    key = row.get('key')
    if not isinstance(key, str) or not key.startswith(ROUTERAI_TURN_PREFIX):
        return None
    try:
        at = datetime.strptime(str(row.get('at')), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return at.timestamp()


OMP_STARTUP_LOG = re.compile(r"logs:\s*(\S+\.log)")
OMP_STARTUP_PHASE = re.compile(r"Still starting after (\d+)s\s+[—-]\s+phase:\s*(.+)")


def _iso_epoch(text):
    """Epoch seconds for an ISO-8601 timestamp (with Z or offset), else None."""
    try:
        return datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def omp_startup_timing(stream, pid, spawned_at, log_dir=None):
    """Seconds from engine spawn to omp local-startup milestones, for a first-output cut.

    Decodes the bounded omp stream preamble/session event and the per-process omp debug log.
    ``startup_s`` is spawn to the log's ``provider proxy resolved`` line (the last local step
    before the provider request); ``session_s`` is spawn to the stream's session timestamp;
    ``omp_log_first_s`` is spawn to the log's first line; ``omp_log_last_s`` is spawn to the
    last log line before that resolution (or the last line the process wrote when it was cut
    before resolving, a lower bound on how long local startup ran). Unreadable or absent
    markers stay absent (UNKNOWN), never 0.
    """
    if spawned_at is None:
        return {}
    result = {}
    phases = []
    log_path = None
    saw_event = False
    try:
        with Path(stream).open('rb') as handle:
            for line in handle:
                stripped = line.lstrip()
                if stripped.startswith(b'{') or stripped.startswith(b'['):
                    saw_event = True
                    # JSON events carry the wake prompt verbatim; its quoted chat or wall text can
                    # contain omp startup lines from another wake. Event payloads are never local
                    # startup evidence, and only the small session event is decoded from here.
                    if len(line) > 262144:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(event, dict) and event.get('type') == 'session':
                        session_epoch = _iso_epoch(event.get('timestamp'))
                        if session_epoch is not None:
                            result['session_s'] = round(session_epoch - spawned_at, 1)
                        break
                    continue
                if saw_event:
                    continue
                text = line.decode('utf-8', 'replace')
                match = OMP_STARTUP_PHASE.search(text)
                if match:
                    phases.append(match.groups())
                if log_path is None:
                    for candidate_match in OMP_STARTUP_LOG.finditer(text):
                        candidate = Path(candidate_match.group(1))
                        if (candidate.name.startswith('omp.') and candidate.parent.name == 'logs'
                                and candidate.is_file()):
                            log_path = candidate
                            break
    except OSError:
        pass
    if phases:
        elapsed, phase = phases[-1]
        result['startup_phase_s'] = int(elapsed)
        result['startup_phase'] = phase.strip()[:120]
    if log_path is None and pid is not None:
        directory = Path(log_dir) if log_dir is not None else Path.home() / '.omp' / 'logs'
        try:
            candidates = [p for p in directory.glob(f'omp.*.{pid}.log') if p.is_file()]
        except OSError:
            candidates = []
        if candidates:
            log_path = max(candidates, key=lambda p: p.stat().st_mtime)
    if log_path is None:
        return result
    first_log = last_log = provider_request = None
    try:
        with Path(log_path).open('rb') as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                epoch = _iso_epoch(row.get('timestamp'))
                if epoch is None:
                    continue
                if first_log is None:
                    first_log = epoch
                last_log = epoch
                if row.get('message') == 'provider proxy resolved' and provider_request is None:
                    provider_request = epoch
                    break
    except OSError:
        return result
    if first_log is not None:
        result['omp_log_first_s'] = round(first_log - spawned_at, 1)
    if last_log is not None:
        result['omp_log_last_s'] = round(last_log - spawned_at, 1)
    if provider_request is not None:
        result['startup_s'] = round(provider_request - spawned_at, 1)
    return result

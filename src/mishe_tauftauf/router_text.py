"""Approved parsing adapter for the engine router, the engine's own stream and
the wake-concurrency JSON files."""
from __future__ import annotations

from datetime import datetime
import hashlib
import io
import json
from pathlib import Path
import re
import sys
import time

ROUTE_TORN_READ_RETRY_S = 30.0
"""How long a route-table read waits for a non-atomic edit to finish before failing.

The 2026-11-30 01:21Z torn edit held an undecodable routes.json for about 23 s and
killed three CLI starts; a fail-fast read has no recovery for that window.
"""
ROUTE_TORN_READ_POLL_S = 0.25


RETRY_AFTER_MS = re.compile(r"retry-after-ms=(\d+)")


def retry_after_ms(text) -> int | None:
    """The provider's stated retry-after-ms in an error string, else None.

    Only digits after the literal marker count; anything else returns None and
    the caller falls back to its own cool-off policy.
    """
    m = RETRY_AFTER_MS.search(str(text))
    return int(m.group(1)) if m else None


def is_daily_free_cap(text) -> bool:
    """True when the provider refused on its free-models-per-day cap, which is shared by every free model on the key."""
    return "free-models-per-day" in str(text)


def load_json(path: Path, *, retry_s: float = 0.0):
    """Decode a UTF-8 JSON file; ValueError names the file so a torn write is attributable.

    ``retry_s`` is opt-in: the route table is edited in place by humans and minds,
    so only its reader waits out a short torn window. Other callers, whose writers
    already use ``os.replace``, keep failing on the first bad decode. A read that
    recovers after a retry reports it on stderr: retry is a bounded recovery,
    not evidence that in-place route edits have stopped.
    """
    deadline = time.monotonic() + retry_s
    attempts = 0
    while True:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if attempts:
                print(f"warning: {path.name} decoded after {attempts} torn read(s); the writer still edits it in place",
                      file=sys.stderr)
            return value
        except ValueError as exc:
            # 2026-11-30 01:21Z: a mid-edit engine/routes.json killed three CLI calls with a bare
            # "Expecting ',' delimiter", hiding which state file was being written.
            if retry_s <= 0:
                raise ValueError(f"{path.name} is not valid JSON: {exc}") from exc
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError(f"{path.name} is not valid JSON: {exc}") from exc
            attempts += 1
            time.sleep(min(ROUTE_TORN_READ_POLL_S, remaining))


def stream_events(path: Path, *, malformed: list[int] | None = None, offset: int = 0):
    """Yield the decoded events of an engine JSON-lines stream, oldest first.

    A line that is not a JSON object is not an event: it is skipped, so a
    truncated or interleaved stream yields the events it does hold. A missing
    stream yields no events. When requested, malformed also receives the line
    numbers of rejected JSON-shaped rows. Plain startup diagnostics are omitted.
    ``offset`` starts reading at that byte, for a caller that only wants what
    was written after a boundary it already found (a provider retry, say).
    The events are yielded as they are decoded: an engine stream runs to tens
    of megabytes, and a caller that stops at the first tool call must not pay
    for the rest of the file.
    """
    if not path.exists():
        return
    with path.open("rb") as handle:
        handle.seek(offset)
        lines = io.TextIOWrapper(handle, encoding="utf-8", errors="replace")
        for number, line in enumerate(lines, 1):
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if isinstance(event, dict):
                yield event
            elif malformed is not None and line.lstrip().startswith(("{", "[")):
                malformed.append(number)


RETRY_START = b'"auto_retry_start"'
"""The OMP stream event that opens a fresh provider attempt after a failed one.

Every event before it belongs to an attempt that has ended; only what follows it shows
whether the current attempt is answering (engine_omp.saw_provider_output).
"""

UPSTREAM_ERROR_RE = re.compile(r"\b(5\d\d)\b")
"""A provider 5xx status in an assistant errorMessage."""
RETRY_AFTER_RE = re.compile(r"retry-after-ms=(\d+)")
"""The provider's retry hint beside a 5xx, when it prints one."""


def opencode_go_terminal_error(path: Path) -> str | None:
    """Read a bounded Omp stream tail and label the last completed assistant error.

    Labels cover provider refusals seen on any OMP candidate, not only OpenCode Go:
    a missing key, a missing subscription, HTTP 429 and an upstream 5xx.
    """
    tail_bytes = 2 * 1024 * 1024
    with path.open("rb") as stream:
        end = stream.seek(0, 2)
        start = max(0, end - tail_bytes)
        stream.seek(start - 1 if start else 0)
        starts_inside_line = start and stream.read(1) != b"\n"
        tail = stream.read(end - start)
    lines = tail.split(b"\n")
    # The tail may start partway through an event. Drop that fragment.
    if starts_inside_line:
        lines = lines[1:]
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or event.get("type") != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        if message.get("stopReason") != "error":
            return None
        error = message.get("errorMessage")
        if error == "No API key for provider: opencode-go":
            return "OpenCode Go API key missing"
        if isinstance(error, str) and error.startswith("403 An active OpenCode Go subscription is required"):
            return "OpenCode Go subscription required"
        if isinstance(error, str) and "429" in error:
            return "HTTP 429"
        upstream = UPSTREAM_ERROR_RE.search(error) if error else None
        if error and upstream:
            # A 5xx is the provider's answer, not a local fault: the wake lost its hand-back
            # because the request was refused upstream (novice 2026-12-14 18:55Z: three 503
            # "Endpoint is unavailable" retries, then agent_end with stopReason error).
            retry = RETRY_AFTER_RE.search(error)
            return f"upstream HTTP {upstream.group(1)}" + (f" (retry-after {retry.group(1)})" if retry else "")
        return None
    return None


def _tail_events(path: Path) -> list[dict] | None:
    """The decodable JSON objects of a stream's bounded 2 MiB tail, newest last; None if unreadable.

    The read starts one byte before the window so a line cut by the window is dropped
    rather than half-decoded (the same rule as :func:`opencode_go_terminal_error`).
    """
    tail_bytes = 2 * 1024 * 1024
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            start = max(0, end - tail_bytes)
            stream.seek(start - 1 if start else 0)
            starts_inside_line = start and stream.read(1) != b"\n"
            tail = stream.read(end - start)
    except OSError:
        return None
    lines = tail.split(b"\n")
    if starts_inside_line:
        lines = lines[1:]
    events = []
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _last_message(event: dict) -> dict:
    """The assistant message an event carries: ``message``, else the last ``messages`` entry."""
    message = event.get("message")
    if isinstance(message, dict):
        return message
    messages = event.get("messages")
    return messages[-1] if isinstance(messages, list) and messages and isinstance(messages[-1], dict) else {}


def _terminal_error(path: Path) -> tuple[bool, str | None]:
    """(is terminal provider error, shortlabel) for a stream's last decodable record.

    One rule for both readers: ``ends_on_provider_error`` returns only the flag and
    ``terminal_error_label`` the label, so they can never disagree about whether a tail
    is terminal. A failed ``auto_retry_end``, or a final assistant message with
    ``stopReason`` ``error`` or ``aborted`` carrying an error field (``message`` on a
    ``message_end``/``turn_end``, or the last entry of ``messages`` on an ``agent_end``;
    an ``aborted`` record is a retry the harness cut, and the refusal that caused it
    stays in the tail), or a codex CLI stream's final ``error``/``turn.failed`` event
    (decoded by :func:`codex_text.error_message`: rtail's spent-window wakes of
    2026-12-19 ended ``You've hit your usage limit`` and previously read as a plain
    ``errored`` with no cause). A missing or undecodable tail is terminal with no
    label: no tail, no claim the work was still live. The label is the error text of
    the newest record that carries one, preferring an HTTP status from
    :func:`opencode_go_terminal_error`.
    """
    from . import codex_text
    events = _tail_events(path)
    if not events:
        return True, None
    event = events[-1]
    terminal = (event.get("type") == "auto_retry_end" and event.get("success") is False)
    if codex_text.error_message(event) is not None:
        terminal = True
    message = _last_message(event)
    # A provider refusal that the harness retried and then cut reads ``aborted``
    # with the abort text, not the refusal: the cut keeps errorMessage, so a
    # stopReason of error or aborted with any error field is terminal.
    if message.get("stopReason") in ("error", "aborted") and {"error", "errorStatus", "errorMessage"} & set(message):
        terminal = True
    if not terminal:
        return False, None
    try:
        labelled = opencode_go_terminal_error(path)
    except OSError:
        labelled = None
    if labelled:
        return True, labelled
    for event in reversed(events):
        text = codex_text.error_message(event)
        if text:
            return True, text.splitlines()[0][:120]
        message = _last_message(event)
        # An ``aborted`` record is the harness cutting a retry, not a cause: the
        # provider error that made it retry is earlier in the same tail.
        if message.get("stopReason") != "error":
            continue
        status = message.get("errorStatus")
        lines = str(message.get("errorMessage") or "").strip().splitlines()
        detail = lines[0][:100] if lines else ""
        if status and detail:
            return True, f"HTTP {status}: {detail}"
        if status:
            return True, f"HTTP {status}"
        if detail:
            return True, detail
    return True, None


def ends_on_provider_error(path: Path) -> bool:
    """True when an OMP stream's last decodable record is a terminal provider error (see _terminal_error)."""
    return _terminal_error(path)[0]


def terminal_error_label(path: Path) -> str | None:
    """The provider error an OMP or codex stream ended on, as a short reader label, or None.

    ``ends_on_provider_error`` answers only whether the tail is terminal, and a caller
    that shows that as one word (``fleet_budget``'s no-yield split) reads the same for a
    mind that died mid-work and one the provider refused: rtail's 79 ``errored`` starts on
    2026-12-16 were 51 ``turn.failed: workspace routing discovery failed`` and 28 ``429``
    on opencode-go, each a bookkeeping record with no claimed result. This names the
    cause from the same bounded tail, so None means the tail does not end on a provider
    error (or is missing: no tail, no claim).
    """
    return _terminal_error(path)[1]


_STATUS = re.compile(r"(?:upstream )?HTTP (\d{3})\b")


def provider_class(path: Path) -> str | None:
    """A short class for a stream's terminal error (``HTTP 429``), or None.

    The precise label (:func:`terminal_error_label`) is right for one transcript but
    splits one cause into a row per sample in a summary: gk's three context-overflow
    refusals differ only by token count. The class keeps the status and drops the
    sample text, so the same cause reads as one key.
    """
    label = terminal_error_label(path)
    if not label:
        return None
    status = _STATUS.match(label)
    return f"HTTP {status.group(1)}" if status else label[:60]


def unresolved_model_error(path: Path) -> str | None:
    """Label an OMP stream that holds no events at all because the model did not resolve.

    A withdrawn model produces a *dead start*, not a refusal: ``omp`` prints
    ``Model "provider/x" not found`` to stderr and exits nonzero without writing a
    single JSON line. Because there is no ``message_end`` the JSON labeler
    (:func:`opencode_go_terminal_error`) finds nothing, and the router, which has no
    exception to catch, records an ordinary ``no yield (exit N)`` outcome with no
    cause at all. Measured on 2026-11-30: ``opencode-go/hungerg-free`` stayed routed
    for 14 roles after the provider withdrew it, and three wakes
    (field-review 20:14:17Z, system1 and rust-plan 21:34:45Z) each burned ~13 s on a
    116-byte stream while ``checks/engine-roster-health.py`` was already RED naming
    the exact model. Reads at most 64 KiB and labels only when the complete stream
    fits within that bound; a larger stream could contain events outside the inspected
    bytes, so it stays unlabelled rather than guessed.
    """
    try:
        with path.open("rb") as stream:
            end = stream.seek(0, 2)
            if end > 64 * 1024:
                return None
            stream.seek(0)
            contents = stream.read(end)
    except OSError:
        return None
    model_error = None
    for raw in contents.split(b"\n"):
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        # An event line means the engine ran far enough to emit protocol, so this
        # is not the dead-start class the labeler exists for.
        if line.startswith(("{", "[")):
            return None
        if "not found" not in line:
            continue
        quoted = re.search(r'"([^"\n]+)"\s+not found', line)
        if quoted and model_error is None:
            model_error = quoted.group(1)
    if model_error is None:
        return None
    return f"model {model_error} not found (withdrawn or misspelled; omp wrote no events)"


def unresolved_model_class(path: Path) -> str | None:
    """Short class for a dead start: ``model <id> not found``, or None.

    The summary form of :func:`unresolved_model_error` for counts that name a cause in
    one key (fleet_budget's no-yield split).
    """
    label = unresolved_model_error(path)
    if not label:
        return None
    model_error = label[len("model "):].split(" not found", 1)[0]
    return f"model {model_error} not found"[:60]


def split_cooling_key(key: str) -> tuple:
    """``role|candidate`` -> (role, candidate); a bare candidate has role None."""
    if "|" not in key:
        return None, key
    role, _, cand = key.partition("|")
    return role, cand


def candidate_key_model(key: str) -> str:
    """Model id of a candidate key ``engine:model:account`` ('' when the key has no model)."""
    parts = key.split(":", 2)
    return parts[1] if len(parts) == 3 else ""


def model_provider(model: str) -> str:
    """The provider prefix of a model id: ``opencode-go/x`` -> ``opencode-go``."""
    return str(model).partition("/")[0]


def file_lines(path: Path) -> list:
    return path.read_text(encoding="utf-8").splitlines()


LEDGER_TAIL_BLOCK_BYTES = 64 * 1024
LEDGER_WINDOW_INVERSION_MS = 60_000.0
"""Slack on a windowed ledger read. The ledger is append-ordered, with 80 timestamp
inversions over 44,950 rows and max 8 s on 2026-12-21; a backward read crosses the
window by this margin so an out-of-order row inside the window is still seen."""


def _ledger_line(raw: bytes):
    """One decoded ledger row, or None when the line is not a JSON object."""
    try:
        event = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def _ledger_window_lines(path: Path, since_ms: float) -> list:
    """Ledger lines that can hold a row stamped at or after ``since_ms``, oldest first.

    Reads fixed blocks backwards from the end and stops once an older block's newest
    readable timestamp is below ``since_ms`` minus the inversion margin. A block with
    no readable timestamp cannot place the window, so the read continues to the start
    of the file and the whole ledger is returned (the full-read behaviour for old or
    timestamp-less rows).
    """
    cutoff = since_ms - LEDGER_WINDOW_INVERSION_MS
    blocks = []
    trailing = b""
    with path.open("rb") as handle:
        handle.seek(0, 2)
        pos = handle.tell()
        while pos > 0:
            start = max(0, pos - LEDGER_TAIL_BLOCK_BYTES)
            handle.seek(start)
            data = handle.read(pos - start) + trailing
            pos = start
            lines = data.split(b"\n")
            if pos > 0:
                trailing = lines[0]
                complete = lines[1:]
            else:
                trailing = b""
                complete = lines
            blocks.append(complete)
            newest = None
            for raw in complete:
                event = _ledger_line(raw)
                at = iso_ms(event.get("at")) if event is not None else None
                if at is not None and (newest is None or at > newest):
                    newest = at
            if newest is not None and newest < cutoff:
                break
    return [raw for block in reversed(blocks) for raw in block]


def ledger_tail_lines(path: Path, max_lines: int) -> list[str]:
    """The newest ``max_lines`` physical ledger lines, oldest first, read backwards in blocks.

    A malformed row is still a line: callers that report invalid input as UNKNOWN must see
    the same retained tail :func:`ledger_events` would have decoded. Trailing file newlines
    are not extra blank rows, matching ``Path.read_text().splitlines()``. A missing or
    unreadable file raises ``OSError``; invalid UTF-8 raises ``UnicodeError``.
    """
    if max_lines <= 0:
        return []
    blocks = []
    trailing = b""
    found = 0
    first_block = True
    with path.open("rb") as handle:
        handle.seek(0, 2)
        pos = handle.tell()
        while pos > 0 and found < max_lines:
            start = max(0, pos - LEDGER_TAIL_BLOCK_BYTES)
            handle.seek(start)
            data = handle.read(pos - start) + trailing
            pos = start
            lines = data.split(b"\n")
            if pos > 0:
                trailing = lines[0]
                complete = lines[1:]
            else:
                trailing = b""
                complete = lines
            if first_block and complete and complete[-1] == b"":
                complete = complete[:-1]
            first_block = False
            if complete:
                blocks.append(complete)
                found += len(complete)
    selected = [raw for block in reversed(blocks) for raw in block][-max_lines:]
    return [raw.decode("utf-8") for raw in selected]


def ledger_tail_events(path: Path, max_rows: int) -> list:
    """The newest ``max_rows`` decoded ledger events, oldest first, read backwards in blocks.

    A caller bounded to a row tail (``engine_router.unexplained_opens`` and the
    engine-unexplained-selects check) keeps only the newest rows; reading the whole
    16 MB ledger to slice it made those calls block behind the 2026-12-21 host fs
    stall that already timed out producer arm tails. Malformed lines are skipped,
    the same contract as :func:`ledger_events`. A missing or unreadable file raises
    ``OSError`` so the caller decides whether it is UNKNOWN or an empty ledger.
    """
    if max_rows <= 0:
        return []
    blocks = []
    trailing = b""
    found = 0
    with path.open("rb") as handle:
        handle.seek(0, 2)
        pos = handle.tell()
        while pos > 0 and found < max_rows:
            start = max(0, pos - LEDGER_TAIL_BLOCK_BYTES)
            handle.seek(start)
            data = handle.read(pos - start) + trailing
            pos = start
            lines = data.split(b"\n")
            if pos > 0:
                trailing = lines[0]
                complete = lines[1:]
            else:
                trailing = b""
                complete = lines
            block = []
            for raw in complete:
                event = _ledger_line(raw)
                if event is not None:
                    block.append(event)
            if block:
                blocks.append(block)
                found += len(block)
    events = [event for block in reversed(blocks) for event in block]
    return events[-max_rows:]


def ledger_events(path: Path, skipped: list | None = None, *, since_ms: float | None = None):
    """The decoded routing-ledger events, oldest first.

    A line that is not a JSON object is not an event: it is skipped, so a
    truncated ledger still yields the events it does hold. A missing ledger
    yields no events. Pass a list as `skipped` to receive the 1-based line
    numbers of the rows that were skipped, so a caller can report them.
    A line that is not valid UTF-8 is not decoded with replacement characters
    (that would mint a key that never ran); it is skipped and reported like any
    other unreadable row.

    With ``since_ms``, only the tail that can hold a row stamped at or after that
    epoch-millisecond time is read from disk (see :func:`_ledger_window_lines`);
    `skipped` line numbers are then relative to that tail. Callers that filter
    rows by their own ``at`` timestamp use this to avoid re-decoding the whole
    append-only ledger (16 MB by 2026-12-21; the arm tail's full decode starved
    producers past their start timeout under a host fs stall).
    """
    if not path.exists():
        return
    if since_ms is not None:
        for number, raw in enumerate(_ledger_window_lines(path, since_ms), 1):
            event = _ledger_line(raw)
            if event is not None:
                yield event
            elif skipped is not None and raw.strip():
                # The split of the last block leaves an empty element after the final newline;
                # it is not a row, so it is not reported as a skipped one.
                skipped.append(number)
        return
    with path.open("rb") as lines:
        for number, raw in enumerate(lines, 1):
            event = _ledger_line(raw)
            if event is not None:
                yield event
            elif skipped is not None:
                skipped.append(number)


LEDGER_FINGERPRINT_HEAD_BYTES = 4096
LEDGER_FINGERPRINT_TAIL_BYTES = 512


def ledger_fingerprint(path: Path, offset: int) -> tuple[str, str] | None:
    """(head_sha256, tail_sha256) of the bytes before ``offset``; None when the file is shorter.

    An incremental reader stores this beside its byte offset and compares it before
    continuing: a different fingerprint means the file was replaced or rewritten in place,
    so the saved aggregates no longer describe its prefix and the caller must rescan.
    """
    if path.stat().st_size < offset:
        return None
    head_n = min(offset, LEDGER_FINGERPRINT_HEAD_BYTES)
    tail_n = min(offset, LEDGER_FINGERPRINT_TAIL_BYTES)
    with path.open("rb") as handle:
        head = handle.read(head_n)
        handle.seek(offset - tail_n)
        tail = handle.read(tail_n)
    return hashlib.sha256(head).hexdigest(), hashlib.sha256(tail).hexdigest()


def ledger_scan(path: Path, offset: int = 0, line_number: int = 0):
    """Decode the complete lines of routing-ledger.jsonl starting at byte ``offset``.

    Returns ``(events, skipped, end_offset, end_line)``: the decoded JSON objects, the
    1-based line numbers of the lines that were not a JSON object (``line_number`` counts
    the lines already consumed before ``offset``), the byte offset after the last consumed
    newline, and that line count. A final line without a newline is not consumed: the
    writer may still be completing it, so its bytes stay after ``end_offset`` for the next
    read. A missing or unreadable file raises ``OSError``.
    """
    events, skipped = [], []
    end, lines = offset, line_number
    with path.open("rb") as handle:
        handle.seek(offset)
        for raw in handle:
            if not raw.endswith(b"\n"):
                break
            end = handle.tell()
            lines += 1
            event = _ledger_line(raw)
            if event is not None:
                events.append(event)
            else:
                skipped.append(lines)
    return events, skipped, end, lines


def iso_ms(value) -> float | None:
    """An ISO-8601 UTC timestamp as epoch milliseconds, or None when it cannot be read."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000
    except (TypeError, ValueError):
        return None


def decode_events(text: str):
    """Decode a complete in-memory engine JSON-lines stream, oldest first.

    Unlike ``stream_events`` this is strict: a blank line is ignored, but any
    other line that is not a JSON object makes the whole stream undecodable
    (None). Use it where a truncated or interleaved stream must not be read as
    the events it happens to contain.
    """
    if not isinstance(text, str):
        return None
    events = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            return None
        if not isinstance(event, dict):
            return None
        events.append(event)
    return events


def go_free_listings(stdout: str) -> list[str] | None:
    """Decode a complete Go table. A name is a discovery hint, never a price."""
    expected = None
    names: set[str] = set()
    for line in stdout.splitlines():
        heading = re.fullmatch(r"opencode-go \(([0-9]+)\)", line.strip())
        if heading:
            expected = int(heading[1])
            continue
        if expected is None:
            continue
        if line.startswith("└"):
            if not expected or len(names) != expected:
                return None
            return sorted("opencode-go/" + name for name in names if name.endswith("-free"))
        if line.startswith("│"):
            name = line.split("│")[1].strip()
            if name == "model":
                continue
            if not re.fullmatch(r"[a-zA-Z0-9_.:-]+", name):
                return None
            names.add(name)
    return None

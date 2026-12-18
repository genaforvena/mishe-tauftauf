"""Light-stream retention record: the approved adapter for the reader's own note.

To name a sustained source freeze the light reader must compare its current null
observation with its own previous one, and that comparison needs a small
persisted document. ``discovery`` carries frozen legacy parsing debt and the
frozen budget must not widen to pass a change, so decoding and encoding that
record is an interpretation of external text and lives here as a boundary; the
reader acts on a plain answer.
"""
from __future__ import annotations

import json
import math
import re


def decode_stream_record(text: str) -> dict | None:
    """The retained null observation, or None for absent or malformed text.

    A record that does not decode is not evidence of anything, so the caller
    keeps its single-read name rather than claiming a duration class.
    """
    try:
        record = json.loads(text)
    except ValueError:
        return None
    return record if isinstance(record, dict) else None


def encode_stream_record(record: dict) -> str:
    """The retained observation as one line of sorted-key JSON."""
    return json.dumps(record, sort_keys=True) + "\n"


def decode_stream_log(text: str) -> list[dict]:
    """The retained log's records, or the empty list for absent or unreadable text.

    One unreadable line hides only that line: the log is an audit trail whose
    value is the events it does hold, so a torn or hand-edited line is skipped
    rather than failing the whole read.
    """
    records = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records

def nonblank(text: object) -> str | None:
    """The text itself when it reads as text with visible content, else None.

    Blank-checking is interpretation of external text, so it lives at this
    boundary; readers act on the plain answer and never call ``strip`` on a
    decoded value themselves.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    return text

# The producer's own bounded node-state verdict carries one mode enum. These
# three values mean the node is deliberately not delivering over HTTP: naming
# them is what tells a designed silence from a delivery failure. ON_SENDING and
# UNKNOWN are absent here on purpose — the first declares delivery is on, and
# the second declares nothing a reader may attribute a silence to.
NOT_SENDING_MODES = {
    "ON_COLLECT_ONLY": "collect-only",
    "ON_NOT_RUNNING": "producer-not-running",
    "OFF": "producer-off",
}


def decode_node_state(node_state: object) -> str | None:
    """The producer's declared reason for delivering nothing, or None.

    ``node_state`` is the additive per-node field the producer projects from its
    own host-side verdict, and its ``status`` is the producer's own judgement of
    freshness and shape: anything but ``ok`` is absent, stale or invalid, so it
    declares nothing here. ``None`` therefore means "the producer declares it is
    sending, or declares nothing at all" — a reader that cannot read a
    declaration keeps its own name for the absent channel instead of claiming a
    configured silence it cannot see. Only the documented mode enum is
    interpreted; every other field of the verdict is opaque content.
    """
    if not isinstance(node_state, dict) or node_state.get("status") != "ok":
        return None
    mode = node_state.get("mode")
    if not isinstance(mode, str):
        return None
    return NOT_SENDING_MODES.get(mode)

#: The producer contract of the shared space publication. A file that does
#: not carry this producer is not the space boundary, whatever shape it has.
SPACE_PRODUCER = {"name": "android-body-perception", "entry_point": "watch.py",
                  "mode": "space", "contract": 1}


def decode_space_boundary(text: str | None) -> dict | None:
    """Decode the shared space publication, or return None when it is unreadable."""
    try:
        value = json.loads(text) if text is not None else None
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict):
        return None
    nodes = value.get("nodes")
    if isinstance(nodes, list) and any(
            not isinstance(node, dict)
            or not isinstance(node.get("node"), str)
            or re.fullmatch(r"[a-z0-9][a-z0-9-]*", node["node"]) is None
            for node in nodes):
        return None
    return value


CLOCK_DOMAIN_STATUSES = ("ok", "absent", "invalid", "stale", "unavailable")

#: The only ``clock_bound`` shape a reader acts on. A field of another version
#: is ignored rather than guessed at, so a future producer cannot make an
#: older reader misread a number.
CLOCK_BOUND_VERSION = 1


def decode_clock_domain(clock_domain: object) -> dict | None:
    """The additive per-node clock-offset reading, or None for a malformed field.

    ``clock_domain`` is the versioned ``clock_domain`` node field the producer
    projects from its own ``read_clock_domain`` verdict. Shape validation lives
    here so a reader acts on a plain answer; consistency (nominal within the
    bounds) and freshness (age within ``validity_seconds``) are the reader's
    judgement, never repaired here. An inconsistent reading is preserved, not
    coerced: the reader sees the nominal as published and names the conflict.

    ``status="unavailable"`` is a producer that ran and could not measure the
    offset - a body with no device-side clock read. It stays unavailable here
    and never becomes an offset, but the one-sided ``clock_bound`` such a
    producer can still establish rides beside it as a decoded value, so a
    reader can say how far the clock may be off instead of only that it is
    unknown.
    """
    if (not isinstance(clock_domain, dict) or type(clock_domain.get("version")) is not int
            or clock_domain["version"] != 1):
        return None
    status = clock_domain.get("status")
    if status not in CLOCK_DOMAIN_STATUSES:
        return None
    offsets = {key: _finite_number(clock_domain.get(key)) for key in
               ("offset_nominal_s", "offset_min_s", "offset_max_s",
                "observed_at_epoch_s", "validity_seconds")}
    samples = clock_domain.get("samples")
    source = clock_domain.get("source")
    reason = clock_domain.get("reason")
    jump = clock_domain.get("jump")
    if (type(samples) is not int or samples < 0
            or (source is not None and not isinstance(source, str))
            or (reason is not None and not isinstance(reason, str))
            or (jump is not None and not isinstance(jump, dict))):
        return None
    return {"version": 1, "status": status,
            "offset_nominal_s": offsets["offset_nominal_s"],
            "offset_min_s": offsets["offset_min_s"],
            "offset_max_s": offsets["offset_max_s"],
            "observed_at_epoch_s": offsets["observed_at_epoch_s"],
            "validity_seconds": offsets["validity_seconds"],
            "samples": samples, "source": source, "reason": reason, "jump": jump,
            "clock_bound": decode_clock_bound(clock_domain.get("clock_bound"))}


def _finite_number(value: object) -> float | None:
    """A finite float, or None for a bool, a non-number or an overflowing one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def decode_clock_bound(value: object) -> dict | None:
    """The one-sided clock bound a delivered lane publishes, or None.

    A body with no device-side clock read cannot have its offset measured, but
    its delivered rows still bound the offset from one side: each row carries
    the phone's own clock and the host's receipt time, and the difference is
    the clock error plus a transport delay that cannot be negative. The
    producer publishes that as ``phone_minus_host_gte_s`` with the
    ``unbounded_side`` named, never as an offset, because a constant transport
    delay and a constant clock offset produce identical delivered bytes.

    The bound is therefore carried as its own value beside the offset status,
    and a reader must never read it as an offset or as an interval. A field
    that is malformed, of another version, or incomplete is None, which the
    caller treats as absence rather than as a verified zero. ``published``
    false with a null relation is the honest withheld case, not malformed: it
    keeps the reason the lane could not support a bound.
    """
    if not isinstance(value, dict) or type(value.get("version")) is not int:
        return None
    if value["version"] != CLOCK_BOUND_VERSION:
        return None
    published = value.get("published")
    if not isinstance(published, bool):
        return None
    relation = _finite_number(value.get("phone_minus_host_gte_s"))
    if published:
        if relation is None:
            return None
        covered = value.get("covered_rows")
        rows = value.get("rows")
        premise = value.get("premise")
        if (type(covered) is not int or covered < 0 or type(rows) is not int or rows < 0
                or not isinstance(premise, list)
                or any(not isinstance(item, str) for item in premise)):
            return None
    else:
        relation = None
        covered = value.get("covered_rows")
        rows = value.get("rows")
        premise = value.get("premise")
        if type(covered) is not int and covered is not None:
            return None
        if type(rows) is not int and rows is not None:
            return None
        if not isinstance(premise, list):
            premise = []
    side = value.get("unbounded_side")
    withheld = value.get("withheld_reason")
    session = value.get("session_id")
    return {"version": CLOCK_BOUND_VERSION, "published": published,
            "phone_minus_host_gte_s": relation,
            "unbounded_side": side if isinstance(side, str) else None,
            "covered_rows": covered, "rows": rows,
            "premise": list(premise),
            "withheld_reason": withheld if isinstance(withheld, str) else None,
            "session_id": session if isinstance(session, str) else None,
            "delivery_latency_lower_s": _finite_number(value.get("delivery_latency_lower_s"))}


def last_jsonl_object(tail: bytes) -> dict | None:
    """The last non-blank line of a JSONL byte tail, parsed; None when the tail has no line.

    Raises ValueError when that line is not JSON. Used by the Note3 adb sampler reader,
    which keeps only the newest row of a file it does not own.
    """
    lines = [line for line in tail.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if not lines:
        return None
    return json.loads(lines[-1])


def decode_note3_light_samples(data: bytes, *, at_file_start: bool) -> list[tuple[float, float]]:
    """Decode ``(phone_epoch_s, lux)`` light rows from a Note3 body-app observation-log tail.

    Each row is ``<seq> <phone_epoch_s> light lux=<value> ...``. The epoch is the
    phone's own stamp, not host receipt time; a caller pairing it with host time
    must apply a phone-to-host clock offset. A trailing partial line is the
    writer's unfinished append and is dropped, and a partial first line is
    dropped unless the read began at the file start. Unreadable or non-light
    rows are skipped individually.
    """
    pieces = data.decode("utf-8", errors="replace").split("\n")
    lines = [piece.rstrip("\r") for piece in pieces[:-1]]
    if not at_file_start and lines:
        lines = lines[1:]
    samples: list[tuple[float, float]] = []
    for line in lines:
        parts = line.split(" ", 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        try:
            epoch = float(parts[1])
        except ValueError:
            continue
        if not math.isfinite(epoch):
            continue
        tokens = parts[2].split(" ")
        if not tokens or tokens[0] != "light":
            continue
        lux: float | None = None
        for token in tokens[1:]:
            key, sep, value = token.partition("=")
            if sep and key == "lux":
                try:
                    parsed = float(value)
                except ValueError:
                    parsed = None
                if parsed is not None and math.isfinite(parsed):
                    lux = parsed
                break
        if lux is not None:
            samples.append((epoch, lux))
    return samples

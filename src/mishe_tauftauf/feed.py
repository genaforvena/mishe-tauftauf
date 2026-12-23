from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .chat_protocol import OBS_RE, decode_lifecycle, receipt_line
from .feed_errors import FeedError
from .slugs import validate_slug
from .wall_text import addressed

SOURCE_RE = re.compile(r"[A-Za-z0-9._/-]+\Z")
RECEIPT_RE = re.compile(r"wake (?:delivered|refused) top-pain [a-z0-9-]+ for entry [1-9][0-9]*(?: generation=[1-9][0-9]*)?(?: request-id=[A-Za-z0-9._:-]{1,128})?\Z")
INDEX_STRIDE = 128
STREAM_CHUNK_BYTES = 1024 * 1024
"""The block a streaming reader holds at once, independent of the tape length."""
_FRAME_START_TAIL = 256
"""The bytes a frame start can straddle, kept between streaming chunks."""
RESERVED_EXACT = {"mishe-tauftauf"}
RESERVED_PREFIXES = ("prediction/", "observation/")
TASK_CONTROL_TAGS = ("task-state", "task-event", "task-claim", "task-add", "task-close", "task-reopen", "landing")
_INSTALL_HINT = "run tools/install-rust-binaries.sh (it needs cargo) to build the Rust components into the site's bin/"


_PUBLICATION_GUARDS = {}
_PUBLICATION_GUARDS_LOCK = threading.Lock()
_PUBLICATION_DEPTH = threading.local()

# Parsed full-feed reads cost ~0.6s on a multi-megabyte tape and every pane
# re-reads it per frame. Keep one parsed revision per feed path, keyed by the
# index's file metadata, so unchanged frames skip the parse. Any append or
# external rewrite changes inode/size/mtime/ctime and invalidates the entry.
# Entries are (metadata, parsed list, verified). A reader that asks for record
# verification takes only verified revisions; a reader that opts out of record
# verification (verify_records=False) may use either, and an unverified
# revision never replaces a verified one for the same tape revision.
_ENTRIES_CACHE: dict[str, tuple[tuple, list, bool]] = {}
_ENTRIES_CACHE_LOCK = threading.Lock()
_ROLE_ENTRIES_CACHE = OrderedDict()


def _lock_exclusive(fd, *, wait: float | None = None, on_wait=None) -> None:
    """Take an exclusive flock on ``fd``, waiting at most ``wait`` seconds when given.

    flock has no timeout, so a bounded wait is a non-blocking attempt in a short sleep loop.
    Raises TimeoutError naming the lock file when the wait runs out, so a queued caller fails
    visibly instead of being killed at its unit's TimeoutStartSec with no trace.
    """
    if wait is None:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return
    started = time.monotonic()
    deadline = started + wait
    announced = False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if on_wait is not None and not announced:
                on_wait(time.monotonic() - started)
                announced = True
            if time.monotonic() >= deadline:
                raise TimeoutError(f"publication lock {os.readlink(f'/proc/self/fd/{fd}')} "
                                   f"held after {wait:.1f}s")
            time.sleep(0.05)


@contextmanager
def publication_lock(home, *, wait: float | None = None, on_wait=None):
    """Serialize context capture, private admission and publication across writers.

    Reentrant within a thread so one handoff transaction checks both receipts
    before installing its authoritative files. The feed lock remains inference-free.

    ``wait`` bounds how long an exclusive flock is attempted before raising TimeoutError.
    The reporter (``mishe ... failed``) uses it: a process blocked in flock is in
    ``locks_lock_inode_wait``, accounts no CPU and appears in no ``/proc/locks`` row of its own,
    so an unbounded wait was indistinguishable from a hang and burned the unit's 60 s
    TimeoutStartSec (2026-12-10 15:35-15:50Z: 51 failure reports timed out queued behind the
    lock and their failure signals were never published). ``on_wait`` is called once with the
    seconds already waited when the first attempt fails.
    """
    key = str(Path(home).resolve())
    with _PUBLICATION_GUARDS_LOCK:
        guard = _PUBLICATION_GUARDS.setdefault(key, threading.RLock())
    with guard:
        depths = getattr(_PUBLICATION_DEPTH, 'depths', None)
        if depths is None:
            depths = _PUBLICATION_DEPTH.depths = {}
        depth = depths.get(key, 0)
        fd = None
        if depth == 0:
            fd = os.open(Path(home) / '.publication.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                _lock_exclusive(fd, wait=wait, on_wait=on_wait)
            except BaseException:
                # A timed-out wait raises before the finally below exists, so the
                # fd would leak on every refused report (2026-12-10, found by a
                # doubled-budget review re-run). The lock was never taken, so
                # closing is all the cleanup there is.
                os.close(fd)
                raise
        depths[key] = depth + 1
        try:
            yield
        finally:
            if depth:
                depths[key] = depth
            else:
                depths.pop(key, None)
                os.close(fd)


def _reject_record_tag_lines(body: str) -> None:
    """Reject a body that begins a line with the record tag.

    ``_verify_records`` re-resolves tag-prefixed lines on every tape read, so a
    non-canonical such line must never reach the tape. ``append_record`` calls
    this before durably preparing the record, so a rejected publication cannot
    leak an orphan record file.
    """
    for line in body.splitlines():
        if line.lstrip().startswith("[record]"):
            raise FeedError(
                "record explanation must not begin a line with the [record] tag; "
                f"the feed appends the immutable reference itself: {line.strip()!r}")


class Facts:
    """The eligibility facts a framed entry carries, plus its cited record's kind.

    ``mishe-tape frames --facts`` computes the byte-level predicates an outcome
    classification would otherwise re-derive from every body (reserved header,
    reference lines, sole final reference, single line, first reference digest).
    ``kind`` is not the framer's: record verification writes it from the
    ``mishe-records`` child's decision line, so it stays ``None`` on a read that
    did not verify (the writer's own classification, a cached read) and on an
    entry no record is cited from. A consumer that sees ``kind is None`` must
    resolve the kind itself rather than read the entry as un-cited.

    The fields are written once: the framer's five by the framing reader, then
    ``kind`` by the verification pass on the entry's own value. A copy to keep
    the value frozen cost ~0.9 CPU-s over a whole-tape read (two allocations per
    referencing entry) against a ~1.3 CPU-s classifier win, so the value is a
    plain object and the write is the entry's own, never shared between reads.
    """
    __slots__ = ("reserved", "reference_lines", "sole_final", "single_line", "digest", "kind")

    def __init__(self, reserved: bool, reference_lines: int, sole_final: bool,
                 single_line: bool, digest: str | None, kind: str | None = None) -> None:
        self.reserved = reserved
        self.reference_lines = reference_lines
        self.sole_final = sole_final
        self.single_line = single_line
        self.digest = digest
        self.kind = kind

    def __repr__(self) -> str:
        return (f"Facts(reserved={self.reserved!r}, reference_lines={self.reference_lines!r}, "
                f"sole_final={self.sole_final!r}, single_line={self.single_line!r}, "
                f"digest={self.digest!r}, kind={self.kind!r})")


@dataclass(frozen=True)
class FeedEntry:
    sequence: int
    timestamp: str
    source: str
    body: str
    home: Path | None = field(default=None, compare=False, repr=False)
    facts: Facts | None = field(default=None, compare=False, repr=False)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _encode_entry(sequence: int, timestamp: str, source: str, body: str) -> bytes:
    header = f"v1 {sequence:020d} {timestamp} {source} ::\n"
    lines = body.splitlines(keepends=True)
    if not lines:
        lines = [body]
    framed = []
    for line in lines:
        if line.endswith("\n"):
            framed.append("    | " + line)
        else:
            framed.append("    | " + line + "\n")
    terminator = "    .\n" if body.endswith("\n") else "    .-\n"
    return (header + "".join(framed) + terminator).encode("utf-8")


def entry_timestamp(entry: object) -> datetime | None:
    """Decode a ``FeedEntry``'s ISO timestamp to an aware UTC datetime.

    ``None`` means the stamp is absent or unparseable; a caller that cannot
    bound its interval from the tape must read that as not-clean. Textual
    timestamp interpretation lives on this boundary file, not in consumers.
    """
    timestamp = getattr(entry, "timestamp", None)
    if not isinstance(timestamp, str):
        return None
    try:
        return datetime.fromisoformat(timestamp.removesuffix("Z") + "+00:00")
    except (AttributeError, ValueError):
        return None


def _same_home(candidate, home) -> bool:
    """Whether two site homes name the same path.

    ``Path.__eq__`` compares a per-object cached ``_str_normcase``. A wrapper
    built for the comparison never reuses another object's cache, so the string
    is re-normalized every time. Comparing the two paths as they are keeps the
    same test — ``Path(p)`` copies ``p``'s raw parts, so it compares equal to
    ``p`` — while the pass's home is one object shared by every entry, so the
    comparison reuses that object's cache instead of rebuilding it per record.
    """
    if candidate is None or home is None:
        return False
    if isinstance(candidate, Path):
        return candidate == home
    return Path(candidate) == home


def parse_feed(data: bytes, *, start_sequence: int = 1, home: Path | str | None = None,
               facts: bool = False) -> list[FeedEntry]:
    """Frame whole-tape bytes with mishe-tape.

    The bytes ride an anonymous memfd, so the framer reads them through the same
    ``/proc/self/fd`` path as a tape file and no temporary file is written.
    """
    with _tape_memfd(data) as handle:
        return list(_iter_streamed_feed(handle, start_sequence=start_sequence, home=home,
                                        size=len(data), facts=facts))


@contextmanager
def _tape_memfd(data: bytes):
    fd = os.memfd_create("mishe-tape-feed")
    handle = os.fdopen(fd, "w+b", closefd=True)
    try:
        handle.write(data)
        handle.flush()
        yield handle
    finally:
        handle.close()

def _frame_offsets_for_data(data: bytes) -> list[int]:
    """Frame-start byte offsets for whole-tape bytes, from the Rust framer.

    Checkpoint rebuilds already frame ``data`` once through :func:`parse_feed`.
    The offsets come from the same authority via a separate ``--offsets`` pass
    over an identical memfd, never from a second Python regular expression.
    The two passes see the same bytes, so the index cannot disagree with the
    entries it describes.
    """
    with _tape_memfd(data) as handle:
        return _frame_offsets(handle, 0, len(data), start_sequence=1)



class TapeUnknown(RuntimeError):
    """mishe-tape gave a result outside its contract, or no verified binary exists.

    UNKNOWN, never GREEN: a reader that sees this must not fold any entries from
    the read that raised it.
    """


class RecordsUnknown(RuntimeError):
    """mishe-records gave a result outside its contract, or no verified binary exists.

    UNKNOWN, never GREEN: a reader that sees this must not fold any entries from
    the read that raised it.
    """


def _tape_binary() -> str:
    """Resolve the mishe-tape framer. Fails closed; never falls back to Python.

    ``MISHE_TAPE_BIN`` is an explicit override (tests, scratch builds). Otherwise
    the site-local install ``$SITE/bin/mishe-tape`` is used, and it must match the
    sha256 recorded beside it in ``mishe-tape.install.json``.
    """
    override = os.environ.get("MISHE_TAPE_BIN")
    if override:
        if not os.path.isfile(override) or not os.access(override, os.X_OK):
            raise TapeUnknown("MISHE_TAPE_BIN names no executable file")
        return override
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        raise TapeUnknown("mishe-tape unavailable: no site home and no MISHE_TAPE_BIN")
    binary = Path(home) / "bin" / "mishe-tape"
    try:
        record = json.loads((binary.parent / "mishe-tape.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        raise TapeUnknown(f"mishe-tape install missing or unreadable: {exc}; {_INSTALL_HINT}") from exc
    if not isinstance(record, dict):
        raise TapeUnknown("mishe-tape install record is not a JSON object")
    if not os.access(binary, os.X_OK) or record.get("sha256") != digest:
        raise TapeUnknown("mishe-tape install is not executable or does not match its recorded sha256")
    return str(binary)


def _records_binary() -> str:
    """Resolve the mishe-records verifier. Fails closed; never falls back to Python.

    ``MISHE_RECORDS_BIN`` is an explicit override (tests, scratch builds). Otherwise
    the site-local install ``$SITE/bin/mishe-records`` is used, and it must match the
    sha256 recorded beside it in ``mishe-records.install.json``.
    """
    override = os.environ.get("MISHE_RECORDS_BIN")
    if override:
        if not os.path.isfile(override) or not os.access(override, os.X_OK):
            raise RecordsUnknown("MISHE_RECORDS_BIN names no executable file")
        return override
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        raise RecordsUnknown("mishe-records unavailable: no site home and no MISHE_RECORDS_BIN")
    binary = Path(home) / "bin" / "mishe-records"
    try:
        record = json.loads((binary.parent / "mishe-records.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        raise RecordsUnknown(f"mishe-records install missing or unreadable: {exc}") from exc
    if not isinstance(record, dict):
        raise RecordsUnknown("mishe-records install record is not a JSON object")
    if not os.access(binary, os.X_OK) or record.get("sha256") != digest:
        raise RecordsUnknown("mishe-records install is not executable or does not match its recorded sha256")
    return str(binary)


def _records_home(home) -> str:
    """The records store home for ``mishe-role-view --home``.

    Records live beside the feed's own site home (``<home>/records``), which
    the read already carries as ``Feed.home``; the ambient site binding is
    only the fallback for readers that built entries without one. A tape
    directory passed here would resolve every cited record as
    ``<tape>/records/<id>.json`` and the child would refuse the read.
    """
    base = Path(home) if home is not None else None
    if base is None:
        base = Path(os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME") or "")
    return str(base)


def _records_fault(err: str) -> str | None:
    """The bare records message when ``err`` is a records fault, else None.

    ``mishe-role-view`` returns ``io::Result`` from ``main``, so every fault
    is exit 1 and the reason is only in the stderr Debug text: a records
    fault is ``InvalidData`` carrying ``record unavailable: ...``, a framing
    fault carries the framer's message. Exit 2 is the records-only code a
    later binary may use, with the bare message already on stderr.
    """
    if "record unavailable:" not in err:
        return None
    prefix = 'Error: Custom { kind: InvalidData, error: "'
    if err.startswith(prefix) and err.endswith('" }'):
        return err[len(prefix):-3]
    return err


class RoleViewUnknown(RuntimeError):
    """mishe-role-view gave a result outside its contract, or no verified binary exists.

    UNKNOWN, never GREEN: a reader that sees this must not use any view from
    the read that raised it.
    """


def _role_view_binary() -> str:
    """Resolve the mishe-role-view fold. Fails closed; never falls back to Python.

    ``MISHE_ROLE_VIEW_BIN`` is an explicit override (tests, scratch builds). Otherwise
    the site-local install ``$SITE/bin/mishe-role-view`` is used, and it must match the
    sha256 recorded beside it in ``mishe-role-view.install.json``.
    """
    override = os.environ.get("MISHE_ROLE_VIEW_BIN")
    if override:
        if not os.path.isfile(override) or not os.access(override, os.X_OK):
            raise RoleViewUnknown("MISHE_ROLE_VIEW_BIN names no executable file")
        return override
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        raise RoleViewUnknown("mishe-role-view unavailable: no site home and no MISHE_ROLE_VIEW_BIN")
    binary = Path(home) / "bin" / "mishe-role-view"
    try:
        record = json.loads((binary.parent / "mishe-role-view.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        raise RoleViewUnknown(f"mishe-role-view install missing or unreadable: {exc}") from exc
    if not isinstance(record, dict):
        raise RoleViewUnknown("mishe-role-view install record is not a JSON object")
    if not os.access(binary, os.X_OK) or record.get("sha256") != digest:
        raise RoleViewUnknown("mishe-role-view install is not executable or does not match its recorded sha256")
    return str(binary)


def _spawn_frames(handle, *, start_sequence: int, offset: int, size: int, extra=()):
    fd = handle.fileno()
    argv = [_tape_binary(), "frames", f"/proc/self/fd/{fd}",
            "--start", str(start_sequence), "--offset", str(offset), "--size", str(size), *extra]
    # pass_fds keeps the same fd number in the child, so /proc/self/fd/N names the
    # inode the caller captured under the lock, not whatever the path now points to.
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, pass_fds=(fd,), close_fds=True)


def _spawn_role_view(handle, *, role: str, start_sequence: int, offset: int, size: int,
                     home=None):
    """Run the role-view fold over the captured range of the caller's handle.

    Like :func:`_spawn_frames`, the child reads ``/proc/self/fd/N`` so it folds
    the inode the caller locked, not whatever the path names now. ``home`` turns
    on record verification: the child verifies every entry through the
    ``mishe-records`` library in this one pass, so an entry the fold prunes is
    still verified.
    """
    fd = handle.fileno()
    argv = [_role_view_binary(), f"/proc/self/fd/{fd}", role, "--view",
            "--start", str(start_sequence), "--offset", str(offset), "--size", str(size)]
    if home is not None:
        argv += ["--home", str(home)]
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, pass_fds=(fd,), close_fds=True)


def _role_view_stream(handle, *, role: str, start_sequence: int, offset: int, size: int, home=None):
    """The fold line and the view entries, folded by ``mishe-role-view``.

    The child prints ``fold entries=N view=...``, then ``V <sequence>
    <timestamp> <source> <body-bytes>``, the body and a newline for each view
    entry in view order. The first item yielded is the fold line as text, so
    the caller learns the range's entry count (the canonical tail) even though
    only view entries are streamed. The rest are the same ``FeedEntry``
    objects ``_role_view`` returns; a line outside that shape is UNKNOWN, never
    a partial view. With ``home`` set the child verifies every entry through
    the ``mishe-records`` library in this one pass, so an entry the fold
    prunes is still verified; a records fault ends the read with the same
    ``ValueError`` the Python verification pass raises.
    """
    entry_home = Path(home) if home is not None else None
    proc = _spawn_role_view(handle, role=role, start_sequence=start_sequence,
                            offset=offset, size=size, home=home)
    complete = False
    try:
        stdout = proc.stdout
        line = stdout.readline()
        if not line:
            # The child died before any output: read its stderr and map a
            # records fault to the Python pass's ValueError.
            rc = proc.wait()
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            proc.stdout.close()
            proc.stderr.close()
            fault = _records_fault(err) if rc in (1, 2) else None
            if fault is not None:
                raise ValueError(fault)
            raise RoleViewUnknown(f"mishe-role-view exit {rc}: {err}")
        if not line.endswith(b"\n") or not line.startswith(b"fold "):
            raise RoleViewUnknown("mishe-role-view emitted no fold line")
        try:
            fold_line = line[:-1].decode("ascii")
        except UnicodeDecodeError as exc:
            raise RoleViewUnknown(f"mishe-role-view fold line is not ASCII: {exc}") from exc
        fields = dict(part.split("=", 1) for part in fold_line.split(" ")[1:] if "=" in part)
        try:
            entries = int(fields["entries"])
        except (KeyError, ValueError) as exc:
            raise RoleViewUnknown(f"mishe-role-view fold line lacks a valid entries count: {exc}") from exc
        yield fold_line, entries
        while True:
            line = stdout.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                raise RoleViewUnknown("mishe-role-view output truncated mid-header")
            parts = line[:-1].split(b" ", 4)
            if len(parts) != 5 or parts[0] != b"V":
                raise RoleViewUnknown("mishe-role-view emitted a non-contract header")
            try:
                sequence, nbytes = int(parts[1]), int(parts[4])
                timestamp, source = parts[2].decode("ascii"), parts[3].decode("ascii")
            except (ValueError, UnicodeDecodeError) as exc:
                raise RoleViewUnknown(f"mishe-role-view header field invalid: {exc}") from exc
            body = stdout.read(nbytes)
            if len(body) != nbytes or stdout.read(1) != b"\n":
                raise RoleViewUnknown("mishe-role-view body length disagrees with header")
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise RoleViewUnknown(f"mishe-role-view body is not UTF-8: {exc}") from exc
            yield FeedEntry(sequence, timestamp, source, text, entry_home)
        complete = True
    finally:
        if not complete:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        else:
            proc.stdout.close()
            rc = proc.wait()
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            proc.stderr.close()
            # Exit 2 is the records-only code; today every fault is exit 1
            # through io::Result main, so the stderr text decides. Either way
            # the caller sees the Python pass's ValueError with the bare
            # message.
            fault = _records_fault(err) if rc in (1, 2) else None
            if fault is not None:
                raise ValueError(fault)
            if rc != 0:
                raise RoleViewUnknown(f"mishe-role-view exit {rc}: {err}")


def _snapshot_binary() -> str:
    """Resolve the one-pass snapshot reader. Fails closed; never falls back."""
    override = os.environ.get("MISHE_SNAPSHOT_BIN")
    if override:
        if not os.path.isfile(override) or not os.access(override, os.X_OK):
            raise TapeUnknown("MISHE_SNAPSHOT_BIN names no executable file")
        return override
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if not home:
        raise TapeUnknown("mishe-snapshot unavailable: no site home and no MISHE_SNAPSHOT_BIN")
    binary = Path(home) / "bin" / "mishe-snapshot"
    try:
        record = json.loads((binary.parent / "mishe-snapshot.install.json").read_text(encoding="utf-8"))
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        raise TapeUnknown(f"mishe-snapshot install missing or unreadable: {exc}; {_INSTALL_HINT}") from exc
    if not isinstance(record, dict):
        raise TapeUnknown("mishe-snapshot install record is not a JSON object")
    if not os.access(binary, os.X_OK) or record.get("sha256") != digest:
        raise TapeUnknown("mishe-snapshot install is not executable or does not match its recorded sha256")
    return str(binary)


def _spawn_snapshot(handle, *, home, start_sequence: int, offset: int, size: int,
                    project: bool = False, fold: tuple[datetime, list[str]] | None = None):
    """Run the one-pass reader over the captured range of the caller's handle.

    Like :func:`_spawn_frames`, the child reads ``/proc/self/fd/N`` so it reads
    the inode the caller locked. The child frames, computes facts and verifies
    record references in one pass, streaming one ``E`` line per entry, or the
    scan's ``P`` projection lines when ``project`` is set.

    ``fold`` is the scan's ``(window_start, roles)``: when given, the child also
    folds the projection and writes the aggregates on stderr. Both are passed
    rather than re-derived in the child, so the two sides fold one window.
    """
    fd = handle.fileno()
    argv = [_snapshot_binary(), "read", f"/proc/self/fd/{fd}", "--home", str(home),
            "--start", str(start_sequence), "--offset", str(offset), "--size", str(size)]
    if project:
        argv.append("--project")
    if fold is not None:
        window_start, roles = fold
        argv += ["--fold",
                 "--window-start", window_start.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                 "--roles", ",".join(roles)]
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, pass_fds=(fd,), close_fds=True)


def _snapshot_stream(handle, *, home, start_sequence: int = 1, offset: int = 0, size: int,
                     offsets: list[int] | None = None):
    """Entries with facts and cited kinds, streamed by ``mishe-snapshot``.

    One header line per entry:

    ``E <seq> <ts> <src> <nbytes> <reserved> <refs> <sole> <single> <digest> <kind> [<offset>]``

    followed by the body bytes and a newline, where absent digest/kind are
    ``-`` and ``<offset>`` is the entry header's absolute tape offset (added in
    contract 0.2; absent from a 0.1 binary). When ``offsets`` is given, each
    reported offset is appended so a checkpoint rebuild need not frame the tape
    a second time. A framing fault is the same ``FeedError`` the framer raises,
    a verification result the same ``ValueError`` the records pass raises, and a
    records fault ``RecordsUnknown``; any other output is ``TapeUnknown``.
    """
    entry_home = Path(home)
    proc = _spawn_snapshot(handle, home=home, start_sequence=start_sequence,
                           offset=offset, size=size)
    complete = False
    try:
        stdout = proc.stdout
        while True:
            line = stdout.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                raise TapeUnknown("mishe-snapshot output truncated mid-header")
            parts = line[:-1].split(b" ")
            if len(parts) not in (11, 12) or parts[0] != b"E":
                raise TapeUnknown("mishe-snapshot emitted a non-contract header")
            if (parts[5] not in (b"0", b"1") or parts[7] not in (b"0", b"1")
                    or parts[8] not in (b"0", b"1")):
                raise TapeUnknown("mishe-snapshot emitted a non-contract fact flag")
            try:
                sequence, nbytes, references = int(parts[1]), int(parts[4]), int(parts[6])
                timestamp, source = parts[2].decode("ascii"), parts[3].decode("ascii")
                frame_offset = int(parts[11]) if len(parts) == 12 else None
            except (ValueError, UnicodeDecodeError) as exc:
                raise TapeUnknown(f"mishe-snapshot header field invalid: {exc}") from exc
            if references < 0:
                raise TapeUnknown("mishe-snapshot fact line reference count is negative")
            if frame_offset is not None and frame_offset < 0:
                raise TapeUnknown("mishe-snapshot header frame offset is negative")
            digest_raw, kind_raw = parts[9], parts[10]
            if digest_raw == b"-":
                digest = None
            elif len(digest_raw) == 64 and not digest_raw.translate(None, _FACT_HEX):
                digest = digest_raw.decode("ascii")
            else:
                raise TapeUnknown("mishe-snapshot fact line digest is not a digest")
            if kind_raw == b"-":
                kind = None
            else:
                try:
                    kind = kind_raw.decode("ascii")
                except UnicodeDecodeError as exc:
                    raise TapeUnknown(f"mishe-snapshot kind is not ASCII: {exc}") from exc
            body = stdout.read(nbytes)
            if len(body) != nbytes or stdout.read(1) != b"\n":
                raise TapeUnknown("mishe-snapshot body length disagrees with header")
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TapeUnknown(f"mishe-snapshot body is not UTF-8: {exc}") from exc
            facts = Facts(parts[5] == b"1", references, parts[7] == b"1",
                          parts[8] == b"1", digest, kind)
            if offsets is not None and frame_offset is not None:
                offsets.append(frame_offset)
            yield FeedEntry(sequence, timestamp, source, text, entry_home, facts)
        complete = True
    finally:
        if not complete:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        else:
            proc.stdout.close()
            rc = proc.wait()
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            proc.stderr.close()
            if rc == 0:
                pass
            elif rc == 2:
                raise FeedError(err)
            elif rc == 3:
                raise ValueError(err)
            elif rc == 4:
                raise RecordsUnknown(f"mishe-snapshot exit {rc}: {err}")
            else:
                raise TapeUnknown(f"mishe-snapshot exit {rc}: {err}")


@dataclass
class ProjectedEntry:
    """One entry's ``--project`` line: framing facts plus the scan's fold fields.

    ``body`` is present only when the entry's facts do not settle classification
    or the disposition reading needs the prose (a wall outcome), exactly as the
    Rust projection emits it; otherwise it is ``None``.
    """
    sequence: int
    offset: int
    timestamp: str
    source: str
    facts: Facts
    named: list[str]
    wake: tuple[str, int] | None
    dm_target: str | None
    ref_digest: str | None
    outcome_role: str | None
    body: str | None
    home: Path | None = field(default=None, compare=False, repr=False)


_FOLD_LINE = re.compile(r"(?P<tag>[NRWDOSX]) (?P<rest>.*)\Z", re.DOTALL)


def parse_fold_aggregates(raw: bytes) -> dict:
    """Decode the ``--fold`` aggregate block from the reader's stderr bytes.

    The block is the contract in ``rust/mishe-snapshot/CONTRACT.md``: one
    ``N`` line (comma-separated named digests or ``-``), zero or more ``R``
    (digest timestamp), ``W`` (role observation timestamp), ``D`` (sequence
    timestamp source target) lines, an ``O`` line (timestamp role body-bytes)
    followed by exactly that many body bytes and a newline, one ``X`` line, and
    one closing ``S`` (seen tape-start) line. A malformed block, a missing ``S``,
    trailing bytes or a negative count is ``TapeUnknown``: a fold whose output
    cannot be read whole must not be read as a shorter fold.
    """
    named: list[str] = []
    ref_time: list[tuple[str, str]] = []
    wake: list[tuple[str, int, str]] = []
    dms: list[tuple[int, str, str, str]] = []
    outcomes: list[tuple[str, str, str]] = []
    omitted = False
    pos = 0
    end = len(raw)
    seen = None
    tape_start = None
    closed = False
    while pos < end:
        newline = raw.find(b"\n", pos)
        if newline < 0:
            raise TapeUnknown("mishe-snapshot fold block truncated mid-line")
        line = raw[pos:newline]
        pos = newline + 1
        if closed:
            raise TapeUnknown("mishe-snapshot fold block has trailing bytes")
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TapeUnknown(f"mishe-snapshot fold line is not UTF-8: {exc}") from exc
        match = _FOLD_LINE.match(text)
        if match is None:
            raise TapeUnknown("mishe-snapshot fold line is not a contract line")
        tag, rest = match.group("tag"), match.group("rest")
        if tag == "N":
            named = [] if rest == "-" else rest.split(",")
        elif tag == "R":
            digest, _, timestamp = rest.partition(" ")
            if not timestamp:
                raise TapeUnknown("mishe-snapshot fold R line is malformed")
            ref_time.append((digest, timestamp))
        elif tag == "W":
            role, _, tail = rest.partition(" ")
            observation, _, timestamp = tail.partition(" ")
            if not timestamp:
                raise TapeUnknown("mishe-snapshot fold W line is malformed")
            try:
                wake.append((role, int(observation), timestamp))
            except ValueError as exc:
                raise TapeUnknown(f"mishe-snapshot fold W observation invalid: {exc}") from exc
        elif tag == "D":
            parts = rest.split(" ", 3)
            if len(parts) != 4:
                raise TapeUnknown("mishe-snapshot fold D line is malformed")
            try:
                dms.append((int(parts[0]), parts[1], parts[2], parts[3]))
            except ValueError as exc:
                raise TapeUnknown(f"mishe-snapshot fold D sequence invalid: {exc}") from exc
        elif tag == "O":
            timestamp, _, tail = rest.partition(" ")
            role, _, count = tail.partition(" ")
            try:
                nbytes = int(count)
            except ValueError as exc:
                raise TapeUnknown(f"mishe-snapshot fold O length invalid: {exc}") from exc
            if not role or nbytes < 0 or pos + nbytes + 1 > end:
                raise TapeUnknown("mishe-snapshot fold O body disagrees with its length")
            try:
                body = raw[pos:pos + nbytes].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TapeUnknown(f"mishe-snapshot fold O body is not UTF-8: {exc}") from exc
            if raw[pos + nbytes:pos + nbytes + 1] != b"\n":
                raise TapeUnknown("mishe-snapshot fold O body is not newline-terminated")
            pos += nbytes + 1
            outcomes.append((timestamp, role, body))
        elif tag == "X":
            if rest not in ("-", "omitted-outcome-body"):
                raise TapeUnknown("mishe-snapshot fold X line is malformed")
            omitted = rest != "-"
        else:  # S
            count, _, start = rest.partition(" ")
            if not count or closed:
                raise TapeUnknown("mishe-snapshot fold S line is malformed")
            try:
                seen = int(count)
            except ValueError as exc:
                raise TapeUnknown(f"mishe-snapshot fold S count invalid: {exc}") from exc
            tape_start = None if start in ("", "-") else start
            closed = True
    if not closed:
        raise TapeUnknown("mishe-snapshot fold block has no S line")
    return {"named": named, "ref_time": ref_time, "wake": wake, "dms": dms,
            "outcomes": outcomes, "omitted_outcome_body": omitted,
            "seen": seen, "tape_start": tape_start}

def _snapshot_projection_stream(handle, *, home, start_sequence: int = 1, offset: int = 0,
                                size: int, offsets: list[int] | None = None,
                                fold: tuple[datetime, list[str]] | None = None,
                                aggregates: dict | None = None):
    """The scan's per-entry projection, streamed by ``mishe-snapshot --project``.

    One line per entry, then the body only when the projection says the
    classifier or the disposition reading still needs it:

    ``P <seq> <offset> <ts> <src> <nbytes> <reserved> <refs> <sole> <single>
    <digest> <kind> <named,...|-> <wake-role:wake-obs|-> <dm-target|->
    <ref-digest|-> <outcome-role|->``

    Any non-contract line is ``TapeUnknown``; faults exit as in
    :func:`_snapshot_stream`. When ``offsets`` is given, each reported offset
    is appended for a checkpoint rebuild.

    ``fold`` is the scan's ``(window_start, roles)``: the child then folds the
    same projection and writes its aggregates on stderr, which this function
    parses into ``aggregates`` (a caller-owned dict) once the stream is fully
    consumed. A clean pass with no aggregate block is ``TapeUnknown``: a fold
    that was asked for and not delivered cannot stand for the readings.

    The aggregate block is tens of megabytes (one digest per named record on a
    long tape), far beyond a pipe buffer, so stderr is drained by a thread for
    the whole stream: reading it only after ``wait`` deadlocks the child's
    writes against this reader's stdout reads.
    """
    entry_home = Path(home)
    proc = _spawn_snapshot(handle, home=home, start_sequence=start_sequence,
                           offset=offset, size=size, project=True, fold=fold)
    stderr_chunks: list[bytes] = []

    def _drain_stderr():
        try:
            stderr_chunks.append(proc.stderr.read())
        except (OSError, ValueError):
            pass

    stderr_reader = threading.Thread(target=_drain_stderr, name="mishe-snapshot-stderr",
                                     daemon=True)
    stderr_reader.start()
    complete = False
    try:
        stdout = proc.stdout
        while True:
            line = stdout.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                raise TapeUnknown("mishe-snapshot output truncated mid-header")
            parts = line[:-1].split(b" ")
            if len(parts) != 17 or parts[0] != b"P":
                raise TapeUnknown("mishe-snapshot emitted a non-contract projection header")
            if (parts[6] not in (b"0", b"1") or parts[8] not in (b"0", b"1")
                    or parts[9] not in (b"0", b"1")):
                raise TapeUnknown("mishe-snapshot projection fact flag is not 0/1")
            try:
                sequence, frame_offset, nbytes = int(parts[1]), int(parts[2]), int(parts[5])
                references = int(parts[7])
                timestamp, source = parts[3].decode("ascii"), parts[4].decode("ascii")
            except (ValueError, UnicodeDecodeError) as exc:
                raise TapeUnknown(f"mishe-snapshot projection field invalid: {exc}") from exc
            if nbytes < 0 or frame_offset < 0 or references < 0:
                raise TapeUnknown("mishe-snapshot projection count is negative")
            digest_raw, kind_raw = parts[10], parts[11]
            if digest_raw == b"-":
                digest = None
            elif len(digest_raw) == 64 and not digest_raw.translate(None, _FACT_HEX):
                digest = digest_raw.decode("ascii")
            else:
                raise TapeUnknown("mishe-snapshot projection digest is not a digest")
            if kind_raw == b"-":
                kind = None
            else:
                try:
                    kind = kind_raw.decode("ascii")
                except UnicodeDecodeError as exc:
                    raise TapeUnknown(f"mishe-snapshot projection kind is not ASCII: {exc}") from exc
            try:
                named_raw = parts[12]
                named = [] if named_raw == b"-" else [
                    item.decode("utf-8") for item in named_raw.split(b",")]
                wake_raw = parts[13]
                if wake_raw == b"-":
                    wake = None
                else:
                    role_raw, sep, obs_raw = wake_raw.partition(b":")
                    if not sep or not role_raw or not obs_raw:
                        raise TapeUnknown("mishe-snapshot projection wake field is malformed")
                    wake = (role_raw.decode("ascii"), int(obs_raw))
                dm_target = None if parts[14] == b"-" else parts[14].decode("utf-8")
                ref_digest = None if parts[15] == b"-" else parts[15].decode("ascii")
                outcome_role = None if parts[16] == b"-" else parts[16].decode("utf-8")
            except (ValueError, UnicodeDecodeError) as exc:
                raise TapeUnknown(f"mishe-snapshot projection field invalid: {exc}") from exc
            if wake is not None and wake[1] <= 0:
                raise TapeUnknown("mishe-snapshot projection observation is not positive")
            reserved = parts[6] == b"1"
            facts = Facts(reserved, references, parts[8] == b"1", parts[9] == b"1",
                          digest, kind)
            keep_body = (reserved or outcome_role is not None
                         or (references > 0 and (kind is None or kind == "wall-outcome")))
            body = None
            if keep_body:
                raw = stdout.read(nbytes)
                if len(raw) != nbytes or stdout.read(1) != b"\n":
                    raise TapeUnknown("mishe-snapshot projection body length disagrees with header")
                try:
                    body = raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise TapeUnknown(f"mishe-snapshot projection body is not UTF-8: {exc}") from exc
            if offsets is not None:
                offsets.append(frame_offset)
            yield ProjectedEntry(sequence, frame_offset, timestamp, source, facts,
                                 named, wake, dm_target, ref_digest, outcome_role,
                                 body, entry_home)
        complete = True
    finally:
        if not complete:
            proc.kill()
            proc.wait()
            proc.stdout.close()
            stderr_reader.join()
            proc.stderr.close()
        else:
            proc.stdout.close()
            rc = proc.wait()
            stderr_reader.join()
            err = b"".join(stderr_chunks)
            proc.stderr.close()
            if rc != 0:
                text = err.decode("utf-8", "replace").strip()
                if rc == 2:
                    raise FeedError(text)
                if rc == 3:
                    raise ValueError(text)
                if rc == 4:
                    raise RecordsUnknown(f"mishe-snapshot exit {rc}: {text}")
                raise TapeUnknown(f"mishe-snapshot exit {rc}: {text}")
            if fold is not None:
                if aggregates is None:
                    raise TapeUnknown("mishe-snapshot fold aggregates have no consumer")
                aggregates.update(parse_fold_aggregates(err))


def _close_tape(proc, *, complete: bool) -> None:
    """Reap the framer. A reader that stopped early kills it; its exit is not a result."""
    if not complete:
        proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()
        return
    proc.stdout.close()
    rc = proc.wait()
    err = proc.stderr.read().decode("utf-8", "replace").strip()
    proc.stderr.close()
    if rc == 0:
        return
    if rc == 2:
        # Framing fault: the entries before it were already yielded. Same FeedError text as Python.
        raise FeedError(err)
    raise TapeUnknown(f"mishe-tape exit {rc}: {err}")


def _iter_streamed_feed(handle, *, start_sequence: int = 1, home=None,
                        offset: int = 0, size: int | None = None, facts: bool = False):
    """Yield the tape's entries from a byte range, framed by mishe-tape.

    The framing responsibility lives in ``rust/mishe-tape`` (contract:
    ``rust/mishe-tape/CONTRACT.md``). This reader only parses the framer's
    output: ``E <sequence> <timestamp> <source> <nbytes>`` then the body bytes
    and a newline. The range ends at ``size`` as observed under the tape's
    shared lock, and the bytes come from the caller's open handle, so the inode
    the caller captured is the one framed.

    ``facts`` asks the framer for one eligibility-fact line after each entry
    (``F <sequence> <reserved> <reference-lines> <sole-final> <single-line>
    <digest>``) and attaches it to the entry. The flag costs the framer about
    47% of its own frame pass, so only a reader that consumes the facts (the
    classifying snapshot read) asks for them.
    """
    if size is None:
        size = os.fstat(handle.fileno()).st_size
    # The pass's home is constant, so one wrapper serves every entry. Rebuilding
    # it per entry allocated a Path (and re-normalized its string) 299,240 times
    # on the live tape for a value that never changed.
    entry_home = Path(home) if home is not None else None
    extra = ("--facts",) if facts else ()
    proc = _spawn_frames(handle, start_sequence=start_sequence, offset=offset, size=size, extra=extra)
    complete = False
    try:
        stdout = proc.stdout
        while True:
            line = stdout.readline()
            if not line:
                break
            if not line.endswith(b"\n"):
                raise TapeUnknown("mishe-tape output truncated mid-header")
            parts = line[:-1].split(b" ", 4)
            if len(parts) != 5 or parts[0] != b"E":
                raise TapeUnknown("mishe-tape emitted a non-contract header")
            try:
                sequence, nbytes = int(parts[1]), int(parts[4])
                timestamp, source = parts[2].decode("ascii"), parts[3].decode("ascii")
            except (ValueError, UnicodeDecodeError) as exc:
                raise TapeUnknown(f"mishe-tape header field invalid: {exc}") from exc
            body = stdout.read(nbytes)
            if len(body) != nbytes or stdout.read(1) != b"\n":
                raise TapeUnknown("mishe-tape body length disagrees with header")
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError as exc:
                # The contract makes non-UTF-8 a framer fault (exit 2), so a body
                # that reaches here is a contract violation: UNKNOWN.
                raise TapeUnknown(f"mishe-tape body is not UTF-8: {exc}") from exc
            entry_facts = _read_facts(stdout, sequence) if facts else None
            yield FeedEntry(sequence, timestamp, source, text, entry_home, entry_facts)
        complete = True
    finally:
        _close_tape(proc, complete=complete)


_FACT_HEX = b"0123456789abcdef"
_FACT_FLAGS = (b"0", b"1")


def _read_facts(stream, sequence: int) -> Facts:
    """Parse one ``F`` line for ``sequence``; a non-contract line is UNKNOWN.

    Field checks run inline: this is per-tape-entry work, and three helper calls
    plus a hex scan per entry measured ~0.8 CPU-s of a whole-tape read.
    """
    line = stream.readline()
    if not line.endswith(b"\n"):
        raise TapeUnknown("mishe-tape fact line truncated")
    parts = line[:-1].split(b" ")
    if (len(parts) != 7 or parts[0] != b"F"
            or parts[2] not in _FACT_FLAGS or parts[4] not in _FACT_FLAGS
            or parts[5] not in _FACT_FLAGS):
        raise TapeUnknown("mishe-tape emitted a non-contract fact line")
    try:
        reported, reference_lines = int(parts[1]), int(parts[3])
    except ValueError as exc:
        raise TapeUnknown(f"mishe-tape fact line field invalid: {exc}") from exc
    if reported != sequence:
        raise TapeUnknown("mishe-tape fact line names another entry")
    if reference_lines < 0:
        raise TapeUnknown("mishe-tape fact line reference count is negative")
    digest = parts[6]
    if digest == b"-":
        digest = None
    elif len(digest) == 64 and not digest.translate(None, _FACT_HEX):
        digest = digest.decode("ascii")
    else:
        raise TapeUnknown("mishe-tape fact line digest is not a digest")
    return Facts(parts[2] == b"1", reference_lines, parts[4] == b"1", parts[5] == b"1", digest)


def _frame_offsets(handle, offset: int, size: int, *, start_sequence: int = 1) -> list[int]:
    """The byte offsets of every entry frame in a range, framed by mishe-tape.

    The checkpoint's frame index is the list of entry starts. ``start_sequence``
    must be the sequence the range's first frame carries: a mid-tape range
    (``offset > 0``) starts at the cached sequence, or the framer reports a
    non-contiguous sequence fault.
    """
    proc = _spawn_frames(handle, start_sequence=start_sequence, offset=offset, size=size,
                         extra=("--offsets",))
    offsets: list[int] = []
    complete = False
    try:
        for raw in proc.stdout:
            if not raw.endswith(b"\n"):
                raise TapeUnknown("mishe-tape offset line truncated")
            parts = raw[:-1].split(b" ")
            if len(parts) != 3 or parts[0] != b"O":
                raise TapeUnknown("mishe-tape emitted a non-contract offset line")
            try:
                offsets.append(int(parts[2]))
            except ValueError as exc:
                raise TapeUnknown(f"mishe-tape offset invalid: {exc}") from exc
        complete = True
    finally:
        _close_tape(proc, complete=complete)
    return offsets


def read_text_tail(path: Path | str, chars: int) -> str:
    """The last ``chars`` characters of a UTF-8 text file, read in bounded bytes.

    Equal to ``path.read_text(encoding="utf-8")[-chars:]``: universal newlines
    apply, so ``\\r\\n`` and lone ``\\r`` read as ``\\n``. UTF-8 spends at most
    four bytes per character, so the final ``4 * chars`` bytes hold every raw
    character of the tail; newline translation can only shorten that, so the
    window widens until the translated text holds ``chars`` characters or the
    file start is reached. The first character of a window that does not start
    at the file start may be a split sequence, so it is dropped before slicing.
    An unreadable file reads as empty.
    """
    if chars <= 0:
        return ""
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, 2)
            window = 4 * chars
            while True:
                start = max(0, size - window)
                handle.seek(start)
                raw = handle.read(size - start)
                text = raw.decode("utf-8", errors="replace")
                text = text.replace("\r\n", "\n").replace("\r", "\n")
                if start == 0:
                    return text[-chars:]
                if len(text) > chars:
                    return text[1:][-chars:]
                window *= 2
    except OSError:
        return ""


def iter_feed_file(path: Path | str, *, home: Path | str | None = None):
    """Yield the tape's entries without holding the tape in memory.

    The prefix it reads is captured under the tape's shared lock, so it ends
    at an entry boundary even while a writer appends, and the bytes it reads
    are the ones that were on the tape when it looked. The lock is released
    before framing, so a writer's exclusive lock excludes this reader only for
    the capture. Framing is done by mishe-tape (``rust/mishe-tape``).
    """
    path = Path(path)
    with path.open("rb") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
        try:
            size = os.fstat(handle.fileno()).st_size
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        yield from _iter_streamed_feed(handle, home=home, size=size)


def _role_fold(previous, entries, role):
    old = previous or {}
    row = {"control": list(old.get("control", [])), "inbox": deque(old.get("inbox", ()), maxlen=12),
           "recent": deque(old.get("recent", ()), maxlen=12),
           "sources": dict(old.get("sources", {})), "yield": old.get("yield")}
    for entry in entries:
        if entry.source == "seed":
            try:
                match = OBS_RE.fullmatch(receipt_line(entry.body))
                control = None if match else decode_lifecycle(entry)
                keep = match.group(1) == role if match else control.role == role if control else True
            except (ValueError, IndexError):
                keep, control = True, None  # preserve original malformed-control behavior
            if keep:
                row["control"].append(entry)
            if control and control.kind == "yield":
                stamp = entry_timestamp(entry)
                if stamp is None:
                    row["control"].append(entry)
                else:
                    candidate = (stamp, f"chat.log {entry.sequence} {entry.source}", entry)
                    if row["yield"] is None or candidate[:2] > row["yield"][:2]:
                        row["yield"] = candidate
        else:
            row["recent"].append(entry)
            stamp = entry_timestamp(entry)
            if stamp is None:
                row["control"].append(entry)
            else:
                candidate = (stamp, f"chat.log {entry.sequence} {entry.source}", entry)
                previous_source = row["sources"].get(entry.source)
                if previous_source is None or candidate[:2] > previous_source[:2]:
                    row["sources"][entry.source] = candidate
        if addressed(entry, role):
            row["inbox"].append(entry)
    return row


_TAIL_GUARD = 4096


def _prefix_guard(handle, size: int) -> str:
    """Digest of the bytes just before ``size``: a persisted projection must still sit on them."""
    start = max(0, size - _TAIL_GUARD)
    handle.seek(start)
    return hashlib.sha256(handle.read(size - start)).hexdigest()


def _projection_dump(projection) -> dict:
    entries: dict[int, FeedEntry] = {}

    def ref(entry):
        entries[entry.sequence] = entry
        return entry.sequence

    out = {"control": [ref(e) for e in projection["control"]],
           "inbox": [ref(e) for e in projection["inbox"]],
           "recent": [ref(e) for e in projection["recent"]],
           "sources": {name: ref(item[2]) for name, item in projection["sources"].items()},
           "yield": ref(projection["yield"][2]) if projection["yield"] else None}
    out["entries"] = [[e.sequence, e.timestamp, e.source, e.body] for e in entries.values()]
    return out


def _projection_load(data: dict, home: Path) -> dict:
    by_seq = {seq: FeedEntry(seq, stamp, source, body, home) for seq, stamp, source, body in data["entries"]}

    def candidate(entry):
        stamp = entry_timestamp(entry)
        return (stamp, f"chat.log {entry.sequence} {entry.source}", entry)

    return {"control": [by_seq[n] for n in data["control"]],
            "inbox": deque((by_seq[n] for n in data["inbox"]), maxlen=12),
            "recent": deque((by_seq[n] for n in data["recent"]), maxlen=12),
            "sources": {name: candidate(by_seq[n]) for name, n in data["sources"].items()},
            "yield": candidate(by_seq[data["yield"]]) if data["yield"] is not None else None}


class _RecordsChild:
    """One ``mishe-records verify`` child, driven as a stream.

    Record verification and the verified store live in ``rust/mishe-records``
    (contract: ``rust/mishe-records/CONTRACT.md``). The pass composes it the way
    ``_iter_streamed_feed`` composes the framer: the child reads framed entries
    on stdin and writes one decision line per entry on stdout.

    The child buffers its decisions and flushes them only when its buffer fills
    or at exit (``serve``/``write_out`` in the Rust source), so a per-entry
    write-then-read loop deadlocks. The caller therefore writes every entry
    while a drain thread reads the child's stdout: it validates the ``V``/``N``/
    ``S`` decisions and, when the caller wants payloads, the ``P`` bodies that
    follow them, filling the caller's sink. ``commit`` closes stdin, joins the
    drain and maps the exit status; ``close`` reaps an abandoned child.
    """

    def __init__(self, home: Path, *, payloads: bool, sink: dict | None):
        argv = [_records_binary(), "verify", "--home", str(home)]
        if payloads:
            argv.append("--payloads")
        self._payloads = payloads
        self._sink = sink
        self._kinds: dict[int, str] = {}
        self._error: Exception | None = None
        self._broken = False
        self._committed = False
        self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, close_fds=True)
        self._thread = threading.Thread(target=self._drain, name="mishe-records-drain", daemon=True)
        self._thread.start()

    def _drain(self) -> None:
        """Read the child's decisions. A failure here stops the child so the writer unblocks."""
        try:
            stdout = self._proc.stdout
            while True:
                line = stdout.readline()
                if not line:
                    return
                if not line.endswith(b"\n"):
                    raise RecordsUnknown("mishe-records output truncated mid-decision")
                head, _, rest = line[:-1].decode("ascii", "replace").partition(" ")
                if head not in ("V", "N", "S"):
                    raise RecordsUnknown(f"mishe-records emitted a non-contract decision: {line!r}")
                # `<sequence>`, then — contract 0.4 and later — the cited record's kind.
                # `S` never carries one and a 0.3 binary emits none, so the field is
                # optional here. It is kept per sequence: after `commit` joins this
                # drain, `kinds()` is the whole pass's answer and the classifying
                # read attaches it to the entry it was given for.
                sequence_field, _, kind = rest.partition(" ")
                try:
                    sequence = int(sequence_field)
                except ValueError as exc:
                    raise RecordsUnknown(f"mishe-records decision sequence invalid: {exc}") from exc
                if kind and head in ("V", "N"):
                    self._kinds[sequence] = kind
                if self._payloads and head in ("V", "N"):
                    header = stdout.readline()
                    if not header.endswith(b"\n"):
                        raise RecordsUnknown("mishe-records payload header truncated")
                    parts = header[:-1].split(b" ")
                    if len(parts) != 3 or parts[0] != b"P":
                        raise RecordsUnknown("mishe-records emitted a non-contract payload header")
                    try:
                        declared, count = int(parts[1]), int(parts[2])
                    except ValueError as exc:
                        raise RecordsUnknown(f"mishe-records payload header invalid: {exc}") from exc
                    if declared != sequence:
                        raise RecordsUnknown("mishe-records payload sequence disagrees with its decision")
                    body = stdout.read(count)
                    if len(body) != count or stdout.read(1) != b"\n":
                        raise RecordsUnknown("mishe-records payload length disagrees with its header")
                    if self._sink is not None:
                        try:
                            self._sink[sequence] = json.loads(body)
                        except ValueError as exc:
                            raise RecordsUnknown(f"mishe-records payload is not JSON: {exc}") from exc
        except Exception as exc:  # a thread cannot raise into the writing thread
            self._error = exc
            try:
                self._proc.kill()
            except OSError:
                pass

    def write(self, entry) -> None:
        """Send one framed entry, in the framer's own ``E`` form."""
        if self._broken:
            return
        body = entry.body.encode("utf-8")
        header = f"E {entry.sequence} {entry.timestamp} {entry.source} {len(body)}\n".encode("utf-8")
        try:
            stdin = self._proc.stdin
            stdin.write(header)
            stdin.write(body)
            stdin.write(b"\n")
        except (BrokenPipeError, OSError):
            # The child stopped on a fault of its own: its status is read at commit.
            self._broken = True

    def commit(self) -> None:
        """Finish the pass and map the child's exit status."""
        if self._committed:
            return
        self._committed = True
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        self._thread.join()
        self._proc.stdout.close()
        rc = self._proc.wait()
        err = self._proc.stderr.read().decode("utf-8", "replace").strip()
        self._proc.stderr.close()
        if self._error is not None:
            raise self._error
        if rc == 0:
            return
        if rc == 2:
            # A verification result: the Python fault text the pass used to raise.
            raise ValueError(err)
        raise RecordsUnknown(f"mishe-records exit {rc}: {err}")

    def kind_map(self) -> dict[int, str]:
        """The cited kind per sequence, valid after ``commit`` joined the drain."""
        return dict(self._kinds)

    def close(self) -> None:
        """Reap a child the pass abandoned before committing."""
        if self._committed:
            return
        self._committed = True
        try:
            self._proc.kill()
        except OSError:
            pass
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        self._proc.wait()
        self._thread.join()
        self._proc.stdout.close()
        self._proc.stderr.close()


class _VerificationPass:
    """One verification pass over a sequence of entries.

    This is the only implementation of record verification. ``entries()``,
    ``view_entries()``, ``access`` and the role read all run their entries
    through a pass, so the rules live in one place — now ``mishe-records``.

    A pass holds one ``mishe-records`` child per distinct site home and the
    decisions it has produced, so a streamed read pays for the child once
    instead of once per entry.

    The rules are unchanged. Every entry that carries a record reference is
    sent to the child, which serves a hit only while the referenced file keeps
    its verified identity and otherwise runs the full envelope verification
    and stores it. The swap check that binds it is the child's: it flushes
    every 500 pending rows and checks the live records path at least every 500
    records, so a replaced records directory is noticed up to that many
    record-bearing entries later than a one-entry pass, and the pass still
    fails closed.
    """

    def __init__(self):
        self._children: dict[str, _RecordsChild] = {}
        self._home: Path | None = None
        self._child: _RecordsChild | None = None
        self._sink: dict | None = None

    def _child_for(self, entry) -> _RecordsChild:
        home = entry.home
        if home is None:
            # Unreachable in a live read: the framer always sets a home.
            raise RecordsUnknown("record reference without a site home")
        if self._child is not None and _same_home(home, self._home):
            return self._child
        path = home if isinstance(home, Path) else Path(home)
        key = str(path)
        child = self._children.get(key)
        if child is None:
            child = self._children[key] = _RecordsChild(path, payloads=self._sink is not None,
                                                        sink=self._sink)
            if self._child is None:
                self._home, self._child = path, child
        return child

    def verify(self, entries, sink: dict | None = None) -> None:
        """Verify every entry that carries a record reference."""
        if sink is not None:
            if self._sink is not None and self._sink is not sink:
                raise RecordsUnknown("verification pass used with two payload sinks")
            self._sink = sink
        for entry in entries:
            facts = entry.facts
            if facts is not None:
                # The framer already counted this body's reference lines with
                # the same lstrip test, so a facts read does not split every
                # body again to find the entries the child verifies.
                if facts.reference_lines:
                    self._child_for(entry).write(entry)
                continue
            # The substring test is a necessary condition for a line that
            # starts with "[record]" after lstrip, and it skips splitting
            # 112,443 marker-free bodies: 0.34 -> 0.18 CPU-s over the live
            # tape (2026-12-08). A body that only mentions the marker
            # mid-line still goes through the line test. A marker line at
            # column 0 (start of body or right after a newline) needs no
            # split: 198,167 of 198,199 marker bodies on the live tape,
            # 0.14 -> 0.03 s for the scan; every other layout, including
            # indented markers, still takes the line test.
            if "[record]" in entry.body and (
                    entry.body.startswith("[record]") or "\n[record]" in entry.body
                    or any(line.lstrip().startswith("[record]")
                           for line in entry.body.splitlines())):
                self._child_for(entry).write(entry)

    def commit(self) -> None:
        """Store the verified rows of every child and report the first fault."""
        first: Exception | None = None
        for child in self._children.values():
            try:
                child.commit()
            except Exception as exc:  # ValueError (a fault) or RecordsUnknown
                if first is None:
                    first = exc
        if first is not None:
            raise first

    def kinds(self) -> dict[str, dict[int, str]]:
        """The cited kind per entry, keyed by the home's path, after ``commit``.

        A pass over one tape has one home and one child, so this is the kind of
        every entry that cited a record. A caller that asked for the framer's
        facts attaches the kind by that path and sequence; a caller that did
        not ignores this answer.
        """
        return {key: child.kind_map() for key, child in self._children.items()}

    def close(self) -> None:
        """Reap any child the pass abandoned before committing."""
        for child in self._children.values():
            child.close()
        self._children.clear()


def _verified_stream(entries, verification):
    """Yield the entries of a stream, verifying each one as it arrives."""
    for entry in entries:
        verification.verify((entry,))
        yield entry


def _attach_kinds(entries, kinds: dict[str, dict[int, str]]) -> None:
    """Write each entry's cited kind onto the facts value it already carries.

    A pass's answer is keyed by the home's path and the entry's sequence, so an
    entry under any other home is untouched, and an entry with no facts (a
    cached or unverified read) is left exactly as it was. An entry whose kind
    the pass did not report — a 0.3 child, or one that cites no record — keeps
    ``facts.kind`` None, which tells the consumer to resolve it itself. The
    write is in place: rebuilding a frozen copy cost ~0.9 CPU-s of the read.
    """
    for entry in entries:
        facts = entry.facts
        if facts is None or facts.kind is not None:
            continue
        home_kinds = kinds.get(str(entry.home)) if entry.home is not None else None
        if home_kinds:
            kind = home_kinds.get(entry.sequence)
            if kind is not None:
                facts.kind = kind


def _role_view(row):
    selected = {e.sequence: e for e in (*row["control"], *row["inbox"], *row["recent"])}
    for item in row["sources"].values():
        selected[item[2].sequence] = item[2]
    if row["yield"]:
        selected[row["yield"][2].sequence] = row["yield"][2]
    return [selected[n] for n in sorted(selected)]


class Feed:
    """Observation-driven coordination substrate — compared against Pugachev 2025 CodeCRDT §3.2.

    This feed provides the three substrate requirements for observation-driven
    coordination (not explicit message passing):

    (i) observable updates — every ``append`` is observed via ``entries()`` /
        ``role_entries()`` / ``chat.log`` tail (``wall.mind_block`` / ``wall.context``
        poll this substrate; ``wall.message()`` DMs are secondary);
    (ii) deterministic convergence — append-only, sequence-total-ordered per host,
        digest-normalized via ``_digest`` / ``is_peer_copy``
        (``wall_text.document_digest`` SHA-256), no merge divergence;
    (iii) monotonic progress — audit log never rolls back (``_audit_log`` /
        ``record_dispatch_receipt`` never removes committed entries).

    ``wall.py:publication_lock`` (``threading.RLock`` + ``fcntl.flock``) is the
    local OT-like centralized arbiter for writers on one host, not SEC; its
    liveness failure is ``all render slots occupied → LIMITED`` shedding as seen
    on the dashboard cgroup high. SEC convergence here is character-level (feed
    frames) — semantic conflicts (duplicate patch lanes, type mismatches) remain
    5–10% and need reconciliation, per §6.1.
    """
    def __init__(self, home: Path | str):
        self.home = Path(home)
        # Existing sites retain the old tape until their active writers exit.
        # New and migrated sites use their own local chat.log.
        self.path = self.home / ("chat.log" if (self.home / "chat.log").exists()
                                 or not (self.home / "feed").exists() else "feed")
        self.index_path = self.home / "feed.index.json"
        self.identity_path = self.home / "feed.identities.sqlite3"

    @staticmethod
    def _digest(source: str, body: str) -> bytes:
        return hashlib.sha256(source.encode("utf-8") + b"\0" + body.encode("utf-8")).digest()

    @staticmethod
    def _malformed_receipt(source: str, body: str) -> bool:
        return (source == "mishe-tauftauf" and body.startswith(("wake delivered ", "wake refused "))
                and RECEIPT_RE.fullmatch(body) is None)

    def _rebuild_identities(self, handle, index: dict) -> None:
        handle.seek(0)
        entries = parse_feed(handle.read())
        if len(entries) != index["sequence"]:
            raise FeedError("identity rebuild disagrees with feed checkpoint")
        fd, temporary = tempfile.mkstemp(prefix=".feed.identities.", suffix=".sqlite3", dir=self.home)
        os.close(fd)
        try:
            connection = sqlite3.connect(temporary)
            try:
                with connection:
                    connection.execute("PRAGMA synchronous=FULL")
                    connection.execute("CREATE TABLE identities (digest BLOB PRIMARY KEY, sequence INTEGER NOT NULL)")
                    connection.execute("CREATE TABLE meta (sequence INTEGER NOT NULL, metadata TEXT NOT NULL, malformed INTEGER NOT NULL)")
                    for entry in entries:
                        connection.execute("INSERT OR IGNORE INTO identities VALUES (?, ?)",
                                           (self._digest(entry.source, entry.body), entry.sequence))
                    malformed = sum(self._malformed_receipt(e.source, e.body) for e in entries)
                    connection.execute("INSERT INTO meta VALUES (?, ?, ?)",
                                       (index["sequence"], json.dumps(index["metadata"]), malformed))
            finally:
                connection.close()
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.identity_path)
            directory = os.open(self.home, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _catch_up_identities(self, handle, index: dict, connection: sqlite3.Connection,
                             sequence: int, metadata, malformed: int) -> bool:
        """Extend the identity store from the cursor instead of re-parsing the tape.

        The store describes a prefix of one tape revision: ``sequence`` is its
        cursor and ``metadata`` the revision it was built from. When the tape
        only grew (same inode, cursor inside the checkpoint), the entries after
        the cursor are framed from the nearest checkpoint and appended in one
        transaction, so an append interrupted mid-publication does not cost a
        full 300 MB parse on the next append (live 2026-12-21: a 600 s producer
        timeout in this rebuild). Any doubt returns False and the caller does
        the full rebuild: another inode, a cursor outside the checkpoint, a
        framing fault, or a framed count that disagrees with the checkpoint.
        """
        if not isinstance(sequence, int) or not 1 <= sequence <= index["sequence"]:
            return False
        if not metadata or metadata[0] != index["metadata"][0]:
            return False
        start_seq, start_offset = max((seq, offset) for seq, offset in index["checkpoints"]
                                      if seq <= sequence + 1)
        try:
            handle.seek(start_offset)
            entries = list(_iter_streamed_feed(handle, start_sequence=start_seq, home=self.home,
                                              offset=start_offset, size=index["metadata"][1]))
        except (TapeUnknown, FeedError, ValueError, OSError):
            return False
        if (len(entries) != index["sequence"] - start_seq + 1
                or entries[-1].sequence != index["sequence"]):
            return False
        fresh = [entry for entry in entries if entry.sequence > sequence]
        try:
            with connection:
                connection.executemany("INSERT OR IGNORE INTO identities VALUES (?, ?)",
                                       [(self._digest(e.source, e.body), e.sequence) for e in fresh])
                connection.execute("UPDATE meta SET sequence=?, metadata=?, malformed=?",
                                   (index["sequence"], json.dumps(index["metadata"]),
                                    malformed + sum(self._malformed_receipt(e.source, e.body)
                                                    for e in fresh)))
        except sqlite3.DatabaseError:
            return False
        return True

    def _identity_connection(self, handle, index: dict) -> sqlite3.Connection:
        connection = None
        try:
            if not self.identity_path.exists():
                self._rebuild_identities(handle, index)
            # A zero-byte file is a torn or aborted rebuild: the writer that created
            # it crashed (or a reader merely opened the path) before any table existed.
            # Recover by rebuilding from the canonical feed instead of failing every append.
            elif self.identity_path.stat().st_size == 0:
                self.identity_path.unlink()
                self._rebuild_identities(handle, index)
            connection = sqlite3.connect(self.identity_path)
            row = connection.execute("SELECT sequence, metadata, malformed FROM meta").fetchone()
            if row is None or not isinstance(row[2], int) or row[2] < 0:
                raise sqlite3.DatabaseError("identity metadata missing")
            if row[0] != index["sequence"] or row[1] != json.dumps(index["metadata"]):
                try:
                    stored = json.loads(row[1])
                except (TypeError, ValueError):
                    stored = None
                if (isinstance(stored, list)
                        and self._catch_up_identities(handle, index, connection, row[0], stored, row[2])):
                    return connection
                connection.close()
                self._rebuild_identities(handle, index)
                connection = sqlite3.connect(self.identity_path)
            return connection
        except sqlite3.DatabaseError as exc:
            if connection is not None:
                connection.close()
            raise FeedError(f"corrupt feed identity index: {exc}") from exc

    def _indexed_entry(self, handle, index: dict, sequence: int) -> FeedEntry:
        if not isinstance(sequence, int) or not 1 <= sequence <= index["sequence"]:
            raise FeedError("identity index sequence outside canonical feed")
        first_seq, first_offset = max((seq, offset) for seq, offset in index["checkpoints"] if seq <= sequence)
        end_offset = next((offset for seq, offset in index["checkpoints"] if seq > sequence), index["metadata"][1])
        handle.seek(first_offset)
        entries = parse_feed(handle.read(end_offset - first_offset), start_sequence=first_seq, home=self.home)
        found = next((entry for entry in entries if entry.sequence == sequence), None)
        if found is None:
            raise FeedError("identity index points outside canonical feed")
        return found

    def _lookup_identity(self, connection, handle, index: dict, source: str, body: str) -> FeedEntry | None:
        row = connection.execute("SELECT sequence FROM identities WHERE digest=?", (self._digest(source, body),)).fetchone()
        if row is None:
            return None
        entry = self._indexed_entry(handle, index, row[0])
        if entry.source != source or entry.body != body:
            raise FeedError("identity index disagrees with canonical feed")
        return entry

    def read_bytes(self) -> bytes:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return b""

    @staticmethod
    def _metadata(handle) -> list[int]:
        stat = os.fstat(handle.fileno())
        return [stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]

    def _save_index(self, handle, index: dict, metadata: list[int] | None = None) -> None:
        # A checkpoint rebuilt outside the tape lock describes the bytes that
        # were captured, not the file as it is now. Record that captured
        # metadata so the checkpoint keeps describing one exact revision.
        index["metadata"] = list(metadata) if metadata is not None else self._metadata(handle)
        payload = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
        wrapper = {"payload": index, "sha256": hashlib.sha256(payload).hexdigest()}
        fd, temporary = tempfile.mkstemp(prefix=".feed.index.", dir=self.home)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(json.dumps(wrapper, sort_keys=True).encode())
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.index_path)
            directory = os.open(self.home, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _index(self, handle) -> dict:
        index, _ = self._load_index(handle)
        return index

    def _assert_locked_path(self, handle) -> None:
        """Refuse a tape whose path was replaced while the handle was open."""
        if os.stat(self.path).st_ino != os.fstat(handle.fileno()).st_ino:
            raise FeedError("feed path changed while locked")

    def _read_checkpoint(self) -> dict | None:
        """Return the on-disk checkpoint when it is well formed, else None.

        None means the checkpoint is absent or was torn by an interrupted write,
        so the canonical tape has to be parsed to rebuild it. A checkpoint that
        is present but inconsistent is a corruption and raises, so a damaged
        checkpoint still fails closed instead of being silently replaced.
        """
        try:
            wrapper = json.loads(self.index_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            wrapper = None
        except (ValueError, OSError):
            # A zero-byte or truncated checkpoint is a torn or aborted rebuild: the
            # writer that created it crashed before any payload was written, or an
            # out-of-band reader merely opened the path. The canonical tape is intact,
            # so rebuild instead of failing every read and append on that home.
            wrapper = None
        if wrapper is None:
            return None
        try:
            index = wrapper["payload"]
            payload = json.dumps(index, sort_keys=True, separators=(",", ":")).encode()
            if wrapper["sha256"] != hashlib.sha256(payload).hexdigest() or index["version"] != 1:
                raise ValueError("checksum or version mismatch")
            if not isinstance(index["sequence"], int) or not isinstance(index["tail_offset"], int):
                raise ValueError("invalid cursor")
            checkpoints = index["checkpoints"]
            if (not isinstance(checkpoints, list) or
                checkpoints != [[seq, offset] for seq, offset in checkpoints] or
                (index["sequence"] == 0) != (len(checkpoints) == 0) or
                (checkpoints and checkpoints[0] != [1, 0]) or
                any(seq != 1 + pos * INDEX_STRIDE or not isinstance(offset, int) or offset < 0
                    for pos, (seq, offset) in enumerate(checkpoints)) or
                index["tail_offset"] < 0 or index["tail_offset"] > index["metadata"][1]):
                raise ValueError("invalid checkpoints")
            return index
        except (KeyError, TypeError, ValueError) as exc:
            raise FeedError(f"corrupt feed index: {exc}") from exc

    def _load_index(self, handle) -> tuple[dict, bool]:
        """Return the checkpoint and whether it already described this exact file.

        A reused checkpoint is the writer's own record that the tape reached its
        current size through the canonical append that rewrote it. A rebuild means
        the bytes changed without that record, so growth is not necessarily an
        append and a cached read must not be extended.
        """
        index = self._read_checkpoint()
        self._assert_locked_path(handle)
        if index is not None and index["metadata"] == self._metadata(handle):
            return index, True
        handle.seek(0)
        data = handle.read()
        entries = parse_feed(data)
        offsets = _frame_offsets_for_data(data)
        if len(offsets) != len(entries):
            raise FeedError("feed frame index disagrees with canonical parser")
        index = {"version": 1, "sequence": len(entries),
                 "tail_offset": offsets[-1] if offsets else 0,
                 "checkpoints": [[entry.sequence, offsets[n]] for n, entry in enumerate(entries) if n % INDEX_STRIDE == 0]}
        self._save_index(handle, index)
        return index, False

    def _publish_checkpoint(self, index: dict, metadata: list[int]) -> None:
        """Record a rebuilt checkpoint without regressing a newer revision.

        The rebuild happens outside the tape lock, so the file may have grown
        since the bytes were captured, or the path may have been replaced. Save
        under the exclusive lock, and only when the checkpoint on disk does not
        already describe a later revision and the file is still the exact
        revision whose bytes were parsed. A corrupt checkpoint raises instead
        of being silently replaced: it fails closed, as a reader that held the
        shared lock across its own checkpoint save did.
        """
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            current = self._read_checkpoint()
            if current is not None:
                described = current["metadata"]
                if described[0] != metadata[0] or described[1] > metadata[1]:
                    return
            if self._metadata(handle) != list(metadata):
                # The tape grew or was replaced while the reader parsed: the
                # rebuilt index describes bytes that are no longer the whole
                # file, so it must not be published as this file's checkpoint.
                return
            self._save_index(handle, index, metadata)

    @staticmethod
    def _verify_records(entries, sink: dict | None = None) -> dict[str, dict[int, str]]:
        # Record verification and the verified store live in mishe-records. A hit is
        # served only while the referenced file keeps its verified identity; a miss runs
        # the full envelope verification and is stored after the whole pass succeeds.
        # One child serves the whole pass, so the records directory and the store are
        # not reopened per entry; entries under any other home get their own child.
        # The rules live in _VerificationPass; this is the one-shot form of it. The
        # answer is the cited kind per entry, which a facts reader attaches and every
        # other caller ignores.
        verification = _VerificationPass()
        try:
            verification.verify(entries, sink)
            verification.commit()
            return verification.kinds()
        finally:
            verification.close()

    @staticmethod
    def _store_entries(path: Path | str, metadata, entries: list, verified: bool) -> None:
        key = str(path)
        with _ENTRIES_CACHE_LOCK:
            held = _ENTRIES_CACHE.get(key)
            if (not verified and held is not None and held[2]
                    and tuple(held[0]) == tuple(metadata)):
                return
            _ENTRIES_CACHE[key] = (metadata, entries, verified)

    def _extend_entries(self, cached, data: bytes, metadata,
                        verify_records: bool = True) -> list[FeedEntry] | None:
        """Continue a cached full read with the frames appended since it was taken.

        A live pane re-reads the whole tape every tick, so replaying the entire
        history makes its cost grow with the plant. The tape is append-only under
        the feed lock, so reading only the new suffix keeps that cost proportional
        to what changed. Return None unless the suffix is a contiguous continuation
        of the cached revision, so a rewrite or truncation is never read as an
        append and the caller falls back to a full parse. The suffix bytes are
        captured under the tape lock and parsed after it is released.
        """
        previous, entries = cached[0], cached[1]
        if not entries or previous[0] != metadata[0] or previous[1] >= metadata[1]:
            return None
        try:
            parsed = parse_feed(data, start_sequence=entries[-1].sequence + 1, home=self.home)
        except FeedError:
            return None
        if not parsed or parsed[0].sequence != entries[-1].sequence + 1:
            return None
        if verify_records:
            self._verify_records(parsed)
        return entries + parsed

    def _capture(self, handle, start: int, limit: int | None, allow_extend: bool = True,
                 verified: bool = True, facts: bool = False):
        """Capture the revision a reader will parse, under the tape's shared lock.

        The tape is append-only and the writer's exclusive lock excludes every
        reader, so the captured bytes are a consistent revision of the tape. The
        shared lock covers this capture only: parsing, verification and a
        checkpoint rebuild happen after it is released, so a cold full-tape read
        no longer holds the writer off for the length of a parse.

        Returns (mode, captured, span). The modes are "extend" (captured is the
        appended suffix bytes), "range" (captured is the (offset, end_offset)
        byte range the checkpoint names) and "rebuild" (captured is the whole
        (offset, end_offset) range; the checkpoint cannot describe the file).
        Range/rebuild return bounds instead of bytes: the reader streams them
        from the open handle it holds across the lock release, so the 291 MB
        tape is never copied into Python bytes and a second memfd copy
        (live tape snapshot: 862 -> 583 MB peak RSS, 4.7 -> 2.8 s).
        """
        self._assert_locked_path(handle)
        checkpoint = self._read_checkpoint()
        metadata = tuple(self._metadata(handle))
        if checkpoint is None or tuple(checkpoint["metadata"]) != metadata:
            return ("rebuild", (0, metadata[1]), (1, None))
        index = checkpoint
        if start > index["sequence"]:
            return ("empty", b"", (1, index["sequence"]))
        cached = None
        if start == 1 and limit is None and not facts:
            # A facts read parses its own revision: the shared cache holds
            # entries framed without facts, and serving one would silently drop
            # the facts the caller asked for.
            with _ENTRIES_CACHE_LOCK:
                cached = _ENTRIES_CACHE.get(str(self.path))
            # An unverified revision cannot serve a reader that requires verification.
            if cached is not None and verified and not cached[2]:
                cached = None
            if cached is not None and tuple(cached[0]) == metadata:
                return ("cached", b"", cached)
        if allow_extend and cached is not None and cached[0][0] == metadata[0] and cached[0][1] < metadata[1]:
            handle.seek(cached[0][1])
            return ("extend", handle.read(metadata[1] - cached[0][1]), cached)
        checkpoints = index["checkpoints"]
        first_seq, first_offset = max((seq, offset) for seq, offset in checkpoints if seq <= start)
        target = index["sequence"] if limit is None else min(index["sequence"], start + limit - 1)
        end_offset = next((offset for seq, offset in checkpoints if seq > target), metadata[1])
        return ("range", (first_offset, end_offset), (first_seq, target))

    def _role_cache_path(self, role: str) -> Path:
        return self.home / "feed.role-cache" / f"{role}.json"

    def _load_role_cache(self, handle, role: str, metadata):
        """A projection another process persisted, if it still describes this tape's prefix."""
        try:
            wrapper = json.loads(self._role_cache_path(role).read_bytes())
            payload = wrapper["payload"]
            body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            if wrapper["sha256"] != hashlib.sha256(body).hexdigest() or payload["version"] != 1:
                return None
            cached_meta = tuple(payload["metadata"])
            if cached_meta[0] != metadata[0] or cached_meta[1] > metadata[1]:
                return None
            if payload["guard"] != _prefix_guard(handle, cached_meta[1]):
                return None
            return {"metadata": cached_meta, "tail": payload["tail"],
                    "projection": _projection_load(payload["projection"], self.home), "view": None}
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None  # unreadable or stale cache: fall back to the full verified fold

    def _store_role_cache(self, role: str, metadata, tail: int, projection, guard: str) -> None:
        payload = {"version": 1, "metadata": list(metadata), "tail": tail, "guard": guard,
                   "projection": _projection_dump(projection)}
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        wrapper = {"payload": payload, "sha256": hashlib.sha256(body).hexdigest()}
        path = self._role_cache_path(role)
        try:
            path.parent.mkdir(exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=".role.", dir=path.parent)
            with os.fdopen(fd, "wb") as output:
                output.write(json.dumps(wrapper, sort_keys=True).encode())
            os.replace(temporary, path)
        except OSError:
            pass  # the cache only saves work; failing to write it loses nothing

    def role_entries(self, role: str, *, _force_full=False):
        """Verified role control/view projection, without retaining the whole tape.

        Every captured record is verified before pruning. Keep the role's full
        lifecycle, unknown seed evidence, twelve addressed/recent messages and
        global activity witnesses. Full history remains available via entries().
        """
        validate_slug(role)
        key = (str(self.path), role)
        if not self.path.exists():
            return _role_view(_role_fold(None, self.entries(), role))
        handle = self.path.open("rb")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                self._assert_locked_path(handle)
                checkpoint = self._read_checkpoint()
                metadata = tuple(self._metadata(handle))
                valid = checkpoint is not None and tuple(checkpoint["metadata"]) == metadata
                with _ENTRIES_CACHE_LOCK:
                    cached = _ROLE_ENTRIES_CACHE.get(key) if not _force_full else None
                    if cached is None and valid and not _force_full:
                        cached = self._load_role_cache(handle, role, metadata)
                        if cached is not None and cached["metadata"] == metadata:
                            cached["view"] = tuple(_role_view(cached["projection"]))
                            _ROLE_ENTRIES_CACHE[key] = cached
                            return list(cached["view"])
                    if cached is not None and valid and cached["metadata"] == metadata:
                        _ROLE_ENTRIES_CACHE.move_to_end(key)
                        full = _ENTRIES_CACHE.get(str(self.path))
                        if full and tuple(full[0]) == metadata:
                            _ENTRIES_CACHE.pop(str(self.path), None)
                        return list(cached["view"])
                extending = (cached is not None and valid and cached["metadata"][0] == metadata[0]
                             and cached["metadata"][1] < metadata[1])
                start = cached["tail"] + 1 if extending else 1
                offset = cached["metadata"][1] if extending else 0
                size = metadata[1]
            finally:
                # The lock covers the capture only. The bytes this reader
                # parses are bounded by the size it captured, so a writer
                # appending now cannot shift them.
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            tail = start - 1
            # The tape is read as a bounded stream, not as one string. Reading
            # it whole held the raw bytes and every decoded copy alive at
            # once, so a resident supervisor's peak grew with the tape: a
            # 184 MB tape cost 21 s and 466 MB of peak RSS on this plant, and
            # two such supervisors sharing the 3 GiB lifeline slice were
            # killed by the cgroup OOM (2026-11-03 13:53Z, oom_kill 47->48).
            def verified():
                nonlocal tail
                for entry in _iter_streamed_feed(handle, start_sequence=start, home=self.home,
                                                 offset=offset, size=size):
                    tail = entry.sequence
                    yield entry
            retry = False
            if not extending:
                # The single-pass Rust fold: one mishe-role-view pass frames,
                # verifies every entry through the mishe-records library
                # (in-process, so an entry the fold prunes is still verified)
                # and folds, streaming back the view. Measured 3.50 vs 9.99
                # CPU-s on the live tape fixture with an identical view digest
                # (plan 10.121). A records fault surfaces as the same
                # ValueError the Python pass raises; a framing fault as
                # FeedError.
                stream = _role_view_stream(handle, role=role, start_sequence=start,
                                           offset=offset, size=size,
                                           home=_records_home(self.home))
                try:
                    _, count = next(stream)
                    view = list(stream)
                except FeedError:
                    raise
                except ValueError:
                    raise
                tail = start - 1 + count
                # The view is the projection: the child returns exactly the
                # entries _role_view selects, in view order, so the persisted
                # projection is rebuilt from them and an extending read can
                # resume from this tail instead of re-reading the tape.
                projection = _role_fold(None, view, role)
            else:
                # Resuming a persisted projection needs the fold's previous
                # row, which only the Python fold takes. One verification pass
                # serves the whole read: a pass per entry meant a
                # records-directory descriptor, an lstat of the live records
                # path and a store commit for every entry, which the profile
                # attributed to 9 CPU-s of the cold read. The rules are
                # unchanged: every record reference is verified, and the pass
                # fails closed on a replaced records directory.
                verification = _VerificationPass()
                try:
                    try:
                        projection = _role_fold(cached["projection"],
                                                _verified_stream(verified(), verification), role)
                    except FeedError:
                        retry = True
                    else:
                        verification.commit()
                finally:
                    verification.close()
            if retry:
                return self.role_entries(role, _force_full=True)
            if valid and tail != checkpoint["sequence"]:
                raise FeedError("role view disagrees with canonical checkpoint")
            if not valid:
                offsets = _frame_offsets(handle, offset, size, start_sequence=start)
                if len(offsets) != tail:
                    raise FeedError("role view frame index disagrees with canonical parser")
                index = {"version": 1, "sequence": tail, "tail_offset": offsets[-1] if offsets else 0,
                         "checkpoints": [[n + 1, offsets[n]] for n in range(0, tail, INDEX_STRIDE)]}
                self._publish_checkpoint(index, list(metadata))
            if valid and tail == checkpoint["sequence"] and projection is not None:
                self._store_role_cache(role, metadata, tail, projection, _prefix_guard(handle, metadata[1]))
        finally:
            handle.close()
        if projection is None:
            view = tuple(view)
        else:
            view = tuple(_role_view(projection))
        with _ENTRIES_CACHE_LOCK:
            current = _ROLE_ENTRIES_CACHE.get(key)
            if projection is not None and not (current and current["metadata"][0] == metadata[0] and current["metadata"][1] > metadata[1]):
                _ROLE_ENTRIES_CACHE[key] = {"metadata": metadata, "tail": tail,
                                            "projection": projection, "view": view}
                _ROLE_ENTRIES_CACHE.move_to_end(key)
                while len(_ROLE_ENTRIES_CACHE) > 8:
                    _ROLE_ENTRIES_CACHE.popitem(last=False)
            full = _ENTRIES_CACHE.get(str(self.path))
            if full and tuple(full[0]) == metadata:
                _ENTRIES_CACHE.pop(str(self.path), None)
        return list(view)

    def view_entries(self, *, start: int = 1, limit: int = 200, verify_records: bool = True) -> list[FeedEntry]:
        """Bounded indexed presentation read; never rebuild or publish an index.

        Missing/stale checkpoints are unavailable evidence. The canonical writer
        repairs its own index; a presentation must not mutate evidence to read it.

        ``verify_records=False`` serves plain bodies without spawning the
        ``mishe-records`` child, for the one presentation caller (plant_view's
        mail lines) that shows the body text and never consumes the cited
        record. The default keeps full verification for every other reader.
        """
        if start < 1 or not 0 < limit <= 1000:
            raise ValueError("view range must be positive and limited to 1000 entries")
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            self._assert_locked_path(handle)
            checkpoint = self._read_checkpoint()
            if checkpoint is None or tuple(checkpoint["metadata"]) != tuple(self._metadata(handle)):
                raise FeedError("view checkpoint missing or stale; mail UNKNOWN")
            if start > checkpoint["sequence"]:
                return []
            first, offset = max((seq, offset) for seq, offset in checkpoint["checkpoints"] if seq <= start)
            target = min(checkpoint["sequence"], start + limit - 1)
            end = next((offset for seq, offset in checkpoint["checkpoints"] if seq > target),
                       checkpoint["metadata"][1])
            handle.seek(offset)
            data = handle.read(end - offset)
        entries = [entry for entry in parse_feed(data, start_sequence=first, home=self.home)
                   if start <= entry.sequence <= target]
        if verify_records:
            self._verify_records(entries)
        return entries

    def entries(self, *, start: int = 1, limit: int | None = None,
                payloads: dict | None = None, verify_records: bool = True,
                facts: bool = False, trace=None) -> list[FeedEntry]:
        """Parse the tape. verify_records=False skips record payload verification
        for a caller that reads only plain-text entries and verifies any record it
        consumes itself; the parse and tape-level checks still run.

        facts asks the framer for its per-entry eligibility facts and attaches
        the cited record's verified kind to each entry that carries one, so a
        classifier can decide from the read instead of re-deriving both from
        every body. Only the classifying snapshot read asks for them: the flag
        costs the framer about half again its own frame pass, so a default-on
        fact line would tax every role read and tab command for one consumer.

        trace, when given, receives ``stage:snapshot:tape-read:done`` after the
        tape framing and (with verification) ``stage:snapshot:verify-child:done``
        after the records child and kind attach, so a scan's retained or timing
        trace can split the snapshot into tape-read and verify-child seconds. On
        the one-pass snapshot path framing and verification share a single Rust
        stream, so the trace carries ``stage:snapshot:combined-pass:done`` and
        neither split marker: the split is unknown, not zero."""
        if start < 1 or limit is not None and limit < 0:
            raise ValueError("start must be positive and limit nonnegative")
        if not self.path.exists():
            if self.index_path.exists():
                raise FeedError("feed missing while checkpoint exists")
            return []
        if limit == 0:
            return []
        allow_extend = True
        while True:
            with self.path.open("rb") as handle:
                # A shared lock keeps concurrent readers concurrent; the writer's
                # LOCK_EX still excludes every reader. The lock is held only for
                # the capture: parsing and verification follow after it is
                # released, so a cold full-tape read does not starve the writer.
                # The open handle stays on the captured inode while the framer
                # streams its bounded range, so an append now cannot shift it.
                fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
                try:
                    mode, captured, span = self._capture(handle, start, limit, allow_extend,
                                                         verify_records, facts)
                    metadata = tuple(self._metadata(handle))
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                if mode == "cached":
                    return list(span[1])
                if mode == "empty":
                    return []
                if mode == "extend":
                    extended = self._extend_entries(span, captured, metadata, verify_records)
                    if extended is not None:
                        self._store_entries(self.path, metadata, extended, verify_records)
                        return list(extended)
                    # The suffix was not a contiguous continuation of the cached
                    # revision. Read the whole revision instead of splicing it.
                    allow_extend = False
                    continue
                offset, end_offset = captured
                # The classifying full snapshot read runs one Rust pass:
                # framing, facts and record verification in a single stream
                # (mishe-snapshot), so the parent no longer re-encodes every
                # reference-bearing body into a records child. Other shapes
                # keep the composed framer + records path.
                use_snapshot = (facts and verify_records and payloads is None
                                and start == 1 and limit is None and self.home is not None)
                if mode == "rebuild":
                    offsets = None
                    if use_snapshot:
                        snapshot_offsets: list[int] = []
                        entries = list(_snapshot_stream(handle, home=self.home, offset=offset,
                                                        size=end_offset, offsets=snapshot_offsets))
                        if len(snapshot_offsets) == len(entries):
                            offsets = snapshot_offsets
                    else:
                        entries = list(_iter_streamed_feed(handle, home=self.home, facts=facts,
                                                           offset=offset, size=end_offset))
                    if offsets is None:
                        offsets = _frame_offsets(handle, offset, end_offset, start_sequence=1)
                    if len(offsets) != len(entries):
                        raise FeedError("feed frame index disagrees with canonical parser")
                    index = {"version": 1, "sequence": len(entries),
                             "tail_offset": offsets[-1] if offsets else 0,
                             "checkpoints": [[entry.sequence, offsets[n]] for n, entry in enumerate(entries) if n % INDEX_STRIDE == 0]}
                    self._publish_checkpoint(index, list(metadata))
                    target = index["sequence"] if limit is None else min(index["sequence"], start + limit - 1)
                    result = [entry for entry in entries if start <= entry.sequence <= target]
                else:
                    first_seq, target = span
                    if use_snapshot:
                        result = list(_snapshot_stream(handle, start_sequence=first_seq,
                                                       home=self.home, offset=offset, size=end_offset))
                    else:
                        selected = list(_iter_streamed_feed(handle, start_sequence=first_seq, home=self.home,
                                                            offset=offset, size=end_offset, facts=facts))
                        result = [entry for entry in selected if start <= entry.sequence <= target]
                # Fill the sink only on a full verify pass; a cache hit leaves it
                # empty so the caller's projection falls back to per-entry
                # resolution, exactly as before.
                if trace is not None:
                    if use_snapshot:
                        # Framing, facts and record verification share one Rust
                        # pass, so there is no observable tape-read/verify split:
                        # one marker leaves both split fields unknown instead of
                        # reporting the whole pass as tape read and ~0 s verify.
                        trace("stage:snapshot:combined-pass:done")
                    else:
                        trace("stage:snapshot:tape-read:done")
                if not use_snapshot and verify_records:
                    kinds = self._verify_records(result, payloads)
                    if facts:
                        _attach_kinds(result, kinds)
                    if trace is not None:
                        trace("stage:snapshot:verify-child:done")
                if start == 1 and limit is None:
                    self._store_entries(self.path, metadata, list(result), verify_records)
                return result

    def iter_entries(self, *, trace=None):
        """Yield the full verified classifying snapshot without materializing it.

        This is the streaming shape of ``entries(facts=True)``: the same
        captured revision, one ``mishe-snapshot`` pass (framing, facts and
        record verification) and checkpoint rebuild from the emitted frame
        offsets. Consumers that read a whole tape once take this form so the
        316k-entry list does not sit in the readings child's memory. The
        handle stays open while the stream is consumed; closing the generator
        early reaps the child and publishes no checkpoint.

        Unlike ``entries``, this does not populate the shared in-memory entry
        cache: holding that list is the memory cost this path exists to avoid.
        """
        if not self.path.exists():
            if self.index_path.exists():
                raise FeedError("feed missing while checkpoint exists")
            return
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                mode, captured, _span = self._capture(
                    handle, 1, None, True, True, True)
                metadata = tuple(self._metadata(handle))
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            if mode == "empty":
                return
            if mode not in ("range", "rebuild"):
                raise FeedError(f"unexpected snapshot capture mode: {mode}")
            offset, end_offset = captured
            offsets: list[int] = []
            count = 0
            for entry in _snapshot_stream(
                    handle, home=self.home, offset=offset, size=end_offset,
                    offsets=offsets if mode == "rebuild" else None):
                count += 1
                yield entry
            if mode == "rebuild":
                if len(offsets) != count:
                    offsets = _frame_offsets(handle, offset, end_offset, start_sequence=1)
                if len(offsets) != count:
                    raise FeedError("feed frame index disagrees with canonical parser")
                index = {
                    "version": 1, "sequence": count,
                    "tail_offset": offsets[-1] if offsets else 0,
                    "checkpoints": [[1 + n * INDEX_STRIDE, offsets[n]]
                                    for n in range(0, count, INDEX_STRIDE)],
                }
                self._publish_checkpoint(index, list(metadata))
            if trace is not None:
                trace("stage:snapshot:combined-pass:done")

    def iter_projection(self, *, trace=None, fold=None, aggregates=None):
        """Yield the scan's projected entries from one verified snapshot pass.

        Same captured range and checkpoint rebuild as :meth:`iter_entries`, but
        the child emits the ``--project`` lines the three readings fold, keeping
        a body only where classification or disposition still reads it.

        ``fold`` is ``(window_start, roles)``: the child then folds the same
        projection and the parsed aggregate block lands in ``aggregates`` (a
        caller-owned dict) after the stream is exhausted.
        """
        if not self.path.exists():
            if self.index_path.exists():
                raise FeedError("feed missing while checkpoint exists")
            return
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                mode, captured, _span = self._capture(
                    handle, 1, None, True, True, True)
                metadata = tuple(self._metadata(handle))
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            if mode == "empty":
                return
            if mode not in ("range", "rebuild"):
                raise FeedError(f"unexpected snapshot capture mode: {mode}")
            offset, end_offset = captured
            offsets: list[int] = []
            count = 0
            for entry in _snapshot_projection_stream(
                    handle, home=self.home, offset=offset, size=end_offset,
                    offsets=offsets if mode == "rebuild" else None,
                    fold=fold, aggregates=aggregates):
                count += 1
                yield entry
            if mode == "rebuild":
                if len(offsets) != count:
                    offsets = _frame_offsets(handle, offset, end_offset, start_sequence=1)
                if len(offsets) != count:
                    raise FeedError("feed frame index disagrees with canonical parser")
                index = {
                    "version": 1, "sequence": count,
                    "tail_offset": offsets[-1] if offsets else 0,
                    "checkpoints": [[1 + n * INDEX_STRIDE, offsets[n]]
                                    for n in range(0, count, INDEX_STRIDE)],
                }
                self._publish_checkpoint(index, list(metadata))
            if trace is not None:
                trace("stage:snapshot:combined-pass:done")

    def scan(self) -> int:
        """Structurally check the whole tape in bounded memory; return its entry count.

        The canonical parse materializes every entry, which a resident checker
        (the doctor) paid for on a 313,481-entry tape: the list alone crossed the
        unit's 1 GiB memory-high threshold and the run was throttled until its
        timeout. This reads the same bytes through the same framer and discards each
        entry after framing, so a framing or UTF-8 fault still raises
        FeedError and the peak is the largest single entry, not the tape.

        A checkpoint that describes this exact file (same inode, size and
        timestamps) is the canonical count, and a disagreement with it is a
        fault. A tape that grew during the pass is a consistent prefix of the
        entries read and is accepted.
        """
        if not self.path.exists():
            if self.index_path.exists():
                raise FeedError("feed missing while checkpoint exists")
            return 0
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                self._assert_locked_path(handle)
                checkpoint = self._read_checkpoint()
                metadata = tuple(self._metadata(handle))
                count = sum(1 for _ in _iter_streamed_feed(handle, home=self.home,
                                                          size=metadata[1]))
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        if checkpoint is not None and tuple(checkpoint["metadata"]) == metadata:
            if count != checkpoint["sequence"]:
                raise FeedError("feed scan disagrees with canonical checkpoint")
        return count

    def tail_sequence(self) -> int:
        """Return the verified canonical tail without replaying a current feed."""
        if not self.path.exists():
            if self.index_path.exists():
                raise FeedError("feed missing while checkpoint exists")
            return 0
        with self.path.open("rb") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            self._assert_locked_path(handle)
            checkpoint = self._read_checkpoint()
            metadata = tuple(self._metadata(handle))
            if checkpoint is None or tuple(checkpoint["metadata"]) != metadata:
                handle.seek(0)
                data = handle.read()
                index = None
            else:
                index = checkpoint
                data = b""
                if index["sequence"]:
                    handle.seek(index["tail_offset"])
                    data = handle.read()
        if index is None:
            entries = parse_feed(data, home=self.home)
            offsets = _frame_offsets_for_data(data)
            if len(offsets) != len(entries):
                raise FeedError("feed frame index disagrees with canonical parser")
            index = {"version": 1, "sequence": len(entries),
                     "tail_offset": offsets[-1] if offsets else 0,
                     "checkpoints": [[entry.sequence, offsets[n]] for n, entry in enumerate(entries) if n % INDEX_STRIDE == 0]}
            self._publish_checkpoint(index, list(metadata))
            return index["sequence"]
        if index["sequence"]:
            tail = parse_feed(data, start_sequence=index["sequence"])
            if len(tail) != 1:
                raise FeedError("feed tail disagrees with checkpoint")
        return index["sequence"]

    def append(self, source: str, body: str, **kwargs) -> FeedEntry:
        from .observations import validate_home
        validate_home(self.home)
        with publication_lock(self.home):
            return self._append(source, body, **kwargs)

    def _append(self, source: str, body: str, *, reserved: bool = False, once: bool = False,
               request: str | None = None, conflicting: str | None = None,
               task_control: bool = False, context: dict | None = None, commit_guard=None) -> FeedEntry:
        if not SOURCE_RE.fullmatch(source):
            raise FeedError("source must match [A-Za-z0-9._/-]+")
        if not reserved and (source in RESERVED_EXACT or source.startswith(RESERVED_PREFIXES)):
            raise FeedError(f"source {source!r} is reserved for the runtime")
        if not isinstance(body, str) or not body:
            raise FeedError("body must be non-empty UTF-8 text")
        if any(body.lstrip().startswith(f"[{tag}]") for tag in TASK_CONTROL_TAGS):
            if not task_control:
                raise FeedError("reserved task control; use the task CLI for structured operations")
            from .task_state import validate_control
            from .records import payload
            if any(line.lstrip().startswith("[record]") for line in body.splitlines()):
                first = body.splitlines()[0]
                data = payload(FeedEntry(0, "", source, body, self.home))
                validate_control(source, first + "\n" + json.dumps(data))
            else:
                validate_control(source, body)
        try:
            body.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise FeedError(f"body is not UTF-8 encodable: {exc}") from exc
        if "\r" in body:
            # Carriage returns are valid Unicode text, but canonical line framing is LF-only.
            # Preserve them as content rather than accepting CRLF as ambiguous framing.
            pass
        from .observations import validate_home
        validate_home(self.home)
        record_data = None
        if any(line.lstrip().startswith("[record]") for line in body.splitlines()):
            from .records import payload
            record_data = payload(FeedEntry(0, "", source, body, self.home))
            if context is None:
                context = record_data
        # Walls and chat do not need semantic publication admission. Historical
        # checker configuration cannot turn authorized work into a model gate.
        from .wall import settings
        settings(self.home)
        from .post_check import require_prose
        require_prose(self.home, source, body)
        if commit_guard is not None:
            commit_guard()
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            with os.fdopen(fd, "r+b", buffering=0) as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                index = self._index(handle)
                connection = self._identity_connection(handle, index)
                try:
                    if request is not None:
                        malformed = connection.execute("SELECT malformed FROM meta").fetchone()[0]
                        if malformed:
                            raise FeedError("malformed dispatch receipt in feed")
                        if self._lookup_identity(connection, handle, index, source, request) is None:
                            raise FeedError("dispatch receipt requires an existing wake request")
                        if conflicting is not None and self._lookup_identity(connection, handle, index, source, conflicting):
                            raise FeedError("conflicting dispatch receipt for request")
                    if once:
                        existing = self._lookup_identity(connection, handle, index, source, body)
                        if existing is not None:
                            return existing
                    if index["sequence"]:
                        handle.seek(index["tail_offset"])
                        parse_feed(handle.read(), start_sequence=index["sequence"])
                    if record_data is not None:
                        from .records import payload
                        if payload(FeedEntry(0, "", source, body, self.home)) != record_data:
                            raise FeedError("record changed during publication checks; reconcile before posting")
                    sequence = index["sequence"] + 1
                    timestamp = utc_now()
                    encoded = _encode_entry(sequence, timestamp, source, body)
                    handle.seek(0, os.SEEK_END)
                    end_offset = handle.tell()
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                    if (sequence - 1) % INDEX_STRIDE == 0:
                        index["checkpoints"].append([sequence, end_offset])
                    index["tail_offset"] = end_offset
                    index["sequence"] = sequence
                    index["metadata"] = self._metadata(handle)
                    try:
                        with connection:
                            connection.execute("INSERT OR IGNORE INTO identities VALUES (?, ?)",
                                               (self._digest(source, body), sequence))
                            connection.execute("UPDATE meta SET sequence=?, metadata=?, malformed=malformed+?",
                                               (sequence, json.dumps(index["metadata"]),
                                                int(self._malformed_receipt(source, body))))
                    except sqlite3.DatabaseError as exc:
                        raise FeedError(f"feed persisted but identity index update failed: {exc}") from exc
                    self._save_index(handle, index)
                    return FeedEntry(sequence, timestamp, source, body, self.home)
                finally:
                    connection.close()
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise

    def append_runtime(self, source: str, body: str) -> FeedEntry:
        return self.append(source, body, reserved=True)

    def append_task_control(self, source: str, body: str, *, commit_guard=None) -> FeedEntry:
        """Structured task operations own these tags; ordinary chat cannot emit them."""
        from .task_state import validate_control
        from .records import payload
        validate_control(source, body)
        lines = body.splitlines()
        if len(lines) > 1 and lines[1].lstrip().startswith("{"):
            data = payload(FeedEntry(0, "", source, body))
            explanation = "\n".join(lines[2:]).strip()
            if not explanation:
                explanation = str(data.get("reason") or data.get("progress") or data.get("next_step") or "Recorded task operation.")
                if data.get("evidence"):
                    explanation += f" Evidence: {data['evidence']}."
            return self.append_record(source, lines[0] + "\n" + explanation, data,
                                      kind=lines[0].split()[0].strip("[]"), task_control=True, commit_guard=commit_guard)
        return self.append(source, body, task_control=True, commit_guard=commit_guard)

    def append_record(self, source: str, body: str, payload: dict, *, kind: str = "event",
                      **append_kwargs) -> FeedEntry:
        """Persist structured evidence before publishing its readable reference."""
        from .records import prepare
        if not isinstance(body, str) or not body.strip():
            raise FeedError("record explanation must be non-empty text")
        _reject_record_tag_lines(body)
        ref = prepare(self.home, payload, kind=kind)
        append_kwargs.setdefault("context", payload)
        return self.append(source, body.rstrip("\n") + "\n" + ref, **append_kwargs)

    def append_runtime_once(self, source: str, body: str) -> FeedEntry:
        """Append one exact textual receipt atomically across cooperating writers."""
        return self.append(source, body, reserved=True, once=True)

    def record_dispatch_receipt(self, slug: str, sequence: int, outcome: str,
                                *, request_id: str | None = None, generation: int | None = None) -> FeedEntry:
        if outcome not in ("delivered", "refused"):
            raise FeedError("invalid dispatch outcome")
        if request_id is not None and not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
            raise FeedError("invalid dispatch request ID")
        if (request_id is None) != (generation is None):
            raise FeedError("generation and request ID must be supplied together")
        if generation is not None and generation < 1:
            raise FeedError("dispatch generation must be positive")
        suffix = (f" generation={generation}" if generation is not None else "") + (f" request-id={request_id}" if request_id is not None else "")
        request = f"wake requested top-pain {slug} for entry {sequence}"
        opposite = "refused" if outcome == "delivered" else "delivered"
        return self.append(
            "mishe-tauftauf", f"wake {outcome} top-pain {slug} for entry {sequence}{suffix}",
            reserved=True, once=True, request=request,
            conflicting=f"wake {opposite} top-pain {slug} for entry {sequence}{suffix}",
        )
def observation_overhead_estimate(n_agents: int, updates: int) -> int:
    """O(N×U) observation overhead — Pugachev 2025 §4.2.

    Each of ``U`` CRDT/feed updates triggers callbacks in all ``N`` agents.
    Returns ``N * U`` for dashboard annotation; not a limit or SLO. Pure, no I/O.
    """
    if not isinstance(n_agents, int) or not isinstance(updates, int):
        raise ValueError("n_agents and updates must be integers")
    if n_agents < 0 or updates < 0:
        raise ValueError("n_agents and updates must be non-negative")
    return n_agents * updates


def coupling_score(claims: list[dict]) -> float:
    """Heuristic coupling — fraction of claims touching shared state, §5.2.1.

    ``coupling = shared_state_claims / total_claims`` where two claims share
    state if they target the same wall file / same ``target:`` path / same
    board row. Paper threshold: <30% → parallel wins, >50% → sequential wins.
    Pure, no I/O. Empty input → 0.0.
    Operationalizes the paper's post-hoc manual coupling inspection as a
    target-path overlap gauge; not a static data-flow proof.
    Example: ``coupling_score([{\"target\":\"a.py\"},{\"target\":\"a.py\"}]) == 0.5``
    (one duplicate / two claims).
    """
    if not claims:
        return 0.0
    def _target(claim: dict) -> str | None:
        if not isinstance(claim, dict):
            return None
        for key in ("target", "wall", "path", "board_row", "file", "row"):
            value = claim.get(key)
            if isinstance(value, str) and value:
                return value
        return None
    targets = [_target(c) for c in claims]
    n = len(claims)
    from collections import Counter
    counts: Counter = Counter(t for t in targets if t is not None)
    duplicates = sum(cnt - 1 for cnt in counts.values() if cnt > 1)
    return duplicates / n if n else 0.0


def claim_with_verify(entries: list, todo_id: str, agent: str) -> bool:
    """Scan–claim–verify LWW — at-most-one claim, Pugachev 2025 §3.5.

    Groups ``entries`` by ``todo_id`` (substring of ``body`` or ``source`` when
    present; otherwise the caller-passed filtered list is used as-is), picks
    winner = max ``(sequence, source)`` lexicographic — the paper's
    ``(logical clock, clientID)`` LWW register — and reports whether ``agent``
    is that winner. All replicas converge to the same winner deterministically
    regardless of arrival order; losers retry. Verify delay is 50 ms median,
    p95 200 ms per paper — caller should re-read after that delay before
    proceeding iff this returns True. Pure, no I/O, no lock change.
    Used only for claimable TODO-like lanes (e.g. ``kernel-sync-*``, patch
    lanes, wall regions marked ``TODO:``), not free-form prose where blanket
    ``is_peer_copy`` refusal stays.
    """
    if not isinstance(todo_id, str) or not todo_id:
        raise ValueError("todo_id must be non-empty string")
    if not isinstance(agent, str) or not agent:
        raise ValueError("agent must be non-empty string")
    if not entries:
        return False
    filtered = [e for e in entries if todo_id in getattr(e, "body", "") or todo_id in getattr(e, "source", "")]
    pool = filtered if filtered else list(entries)
    if not pool:
        return False
    def _key(entry) -> tuple:
        seq = getattr(entry, "sequence", 0)
        src = getattr(entry, "source", "")
        try:
            seq_i = int(seq)
        except (TypeError, ValueError):
            seq_i = 0
        return (seq_i, str(src))
    winner = max(pool, key=_key)
    return str(getattr(winner, "source", "")) == agent




def read_scan_acquisitions(home: Path, *, window: int = 100) -> list[tuple[datetime, datetime]]:
    """Ordered ``(acquisition start, created)`` pairs per scan receipt (boundary: scan JSON -> datetime).

    Yates et al. §II: monitor age ``Δ(t)=t−u(t)`` where ``u(t)`` is the instant
    the data was observed. A receipt's ``created`` is stamped at acquisition
    *end*, so the observation instant is ``acquisition.start.utc_ns``. Returns
    the last ``window`` pairs sorted by filename, skipping unreadable receipts
    and legacy receipts without a UTC acquisition start (warmup stays unknown).
    Kept in ``feed.py`` because it is the boundary adapter for scan JSON parsing.
    """
    discovery = home / "discovery"
    if not discovery.is_dir():
        return []
    # Walk newest-first and stop once the window is full: the receipt directory grows without
    # bound (1500+ files, ~400 MB), and parsing all of it per scan drove the readings producer
    # past its memory high mark and into a 300 s timeout. Same result as parsing every file.
    limit = window if window is not None and window > 0 else None
    pairs: list[tuple[datetime, datetime]] = []
    for name in reversed(sorted(discovery.glob("scan-*.json"))):
        try:
            doc = json.loads(name.read_text(encoding="utf-8"))
            created = datetime.fromisoformat(str(doc["created"]).replace("Z", "+00:00"))
            start_ns = doc["acquisition"]["start"]["utc_ns"]
            if isinstance(start_ns, bool) or not isinstance(start_ns, int):
                continue
            started = datetime.fromtimestamp(start_ns / 1_000_000_000, timezone.utc)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, json.JSONDecodeError):
            continue
        if created.tzinfo is None:
            continue
        pairs.append((started, created))
        if limit is not None and len(pairs) >= limit:
            break
    pairs.reverse()
    return pairs


SCAN_INDEX_NAME = "scan-index.jsonl"
"""One line per published scan beside the receipts: its receipt stem, ``created`` and verified samples.

The receipts stay the record; this file is a derived cache so a reader that wants
one sense's series does not parse the whole corpus (2,138 receipts / 818 MB and
growing, 2.0 CPU-s per reading on 2026-11-18) on every scan.
"""


def _verified_samples(observations) -> dict[str, int]:
    """Every verified observation whose sample coerces to an int, the rule the receipt reader applies."""
    samples: dict[str, int] = {}
    for obs in observations:
        try:
            if obs.get("state") != "verified" or not isinstance(obs.get("id"), str):
                continue
            samples[obs["id"]] = int(obs["sample"])
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return samples


def _scan_index_line(stem: str, created: str, samples: dict[str, int]) -> str:
    return json.dumps({"id": stem, "created": created, "samples": samples},
                      sort_keys=True, separators=(",", ":")) + "\n"


def append_scan_index(home: Path, receipt: Path, snapshot: dict) -> None:
    """Append one scan receipt's index line.

    ``id`` is the receipt's own filename stem, so the line joins back to a receipt
    without trusting any field inside it. One append, so a concurrent reader sees
    the whole line or none of it. A failure is raised for the caller to record:
    the receipt is already published, and a reader still rebuilds from receipts.
    """
    path = home / "discovery" / SCAN_INDEX_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    line = _scan_index_line(receipt.stem, snapshot["created"],
                            _verified_samples(snapshot.get("observations", []))).encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        while line:
            line = line[os.write(fd, line):]
    finally:
        os.close(fd)


SCAN_RECEIPT_RE = re.compile(r"^scan-\d{8}T\d{6}Z-[0-9a-f]{32}$")
"""A published scan receipt's stem: ``scan-<UTC stamp>-<scan id>`` from ``scan``.

The discovery directory also holds operator notes whose names start with
``scan-`` (e.g. ``scan-pub-index-count-correction-20261205.json``). Counting one
as a receipt makes the derived index look short forever, so every scan falls
back to parsing the whole receipt corpus -- 4951 files, ~800 MB -- and the
readings producer times out at 600 s (2026-12-11: two consecutive EngineTimeout
runs, stack in ``_disk_trend`` -> ``read_scan_series`` -> ``_scan_receipt_rows``).
"""


def _scan_receipts(discovery: Path) -> dict[str, Path]:
    """Receipt filename stem -> path, from the directory listing alone; no receipt is opened."""
    return {name.stem: name for name in sorted(discovery.glob("scan-*.json"))
            if SCAN_RECEIPT_RE.match(name.stem)}


def _scan_index_rows(discovery: Path, receipts: dict[str, Path], sense_id: str):
    """Rows from the derived index, or None when it does not account for every receipt.

    A malformed or duplicate line counts as a gap, so a torn append or a partial
    index rebuilds instead of silently dropping a scan. A line with no receipt is
    ignored: the receipt is the record.
    """
    try:
        text = (discovery / SCAN_INDEX_NAME).read_text(encoding="utf-8")
    except OSError:
        return None
    rows: list[tuple[datetime, int]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        try:
            doc = json.loads(line)
            stem = doc["id"]
            when = datetime.fromisoformat(str(doc["created"]).replace("Z", "+00:00"))
            samples = doc["samples"]
        except (ValueError, TypeError, KeyError):
            continue
        if not isinstance(stem, str) or stem in seen or stem not in receipts:
            continue
        seen.add(stem)
        sample = samples.get(sense_id) if isinstance(samples, dict) else None
        if isinstance(sample, int):
            rows.append((when, sample))
    if seen != set(receipts):
        return None
    return rows


def _scan_receipt_rows(receipts: dict[str, Path], sense_id: str):
    """Parse every receipt once: ``(rows for sense_id, one index line per readable receipt)``.

    Both answers come from the same verified-sample map, so the index and the
    receipt reading cannot drift apart.
    """
    rows: list[tuple[datetime, int]] = []
    index: list[str] = []
    for stem, name in receipts.items():
        try:
            doc = json.loads(name.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        created = doc.get("created")
        if not isinstance(created, str):
            continue
        try:
            when = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            continue
        observations = doc.get("observations", [])
        if not isinstance(observations, list):
            continue
        samples = _verified_samples(observations)
        index.append(_scan_index_line(stem, created, samples))
        if sense_id in samples:
            rows.append((when, samples[sense_id]))
    return rows, index


def _write_scan_index(discovery: Path, index: list[str]) -> None:
    """Replace the index with rebuilt lines. A failed write still leaves the receipt answer standing."""
    temporary = discovery / f".{SCAN_INDEX_NAME}-{os.getpid()}.tmp"
    try:
        temporary.write_text("".join(index), encoding="utf-8")
        os.replace(temporary, discovery / SCAN_INDEX_NAME)
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def read_scan_series(home: Path, sense_id: str) -> list[tuple[datetime, int]]:
    """Read a sense's verified samples from the retained discovery scan corpus.

    Returns (timestamp, sample) tuples sorted by time. This is a boundary
    function: scan files are JSON and parsed here, not in the caller. The
    per-scan index answers when it accounts for every receipt; otherwise the
    receipts are parsed once and the index rebuilt from them.
    """
    discovery = home / "discovery"
    if not discovery.is_dir():
        return []
    receipts = _scan_receipts(discovery)
    if not receipts:
        return []
    rows = _scan_index_rows(discovery, receipts, sense_id)
    if rows is None:
        rows, index = _scan_receipt_rows(receipts, sense_id)
        _write_scan_index(discovery, index)
    rows.sort(key=lambda row: row[0])
    return rows

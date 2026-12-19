"""Decode external tables of process ids.

Three dialects name pids as text: ``ps -eo pid=,ppid=`` (one process per line,
two whitespace-separated decimal columns), ``tmux list-panes -F '#{pane_pid}'``
(one pid per line), and the session/window/pid and watcher tables below.
Internal consumers act on the decoded values, never on the columns. Unreadable
or malformed output yields no pid rather than a guess, so a caller reaps only
processes it can attribute to a known parent. A pane's live import root lives
in its process environment, decoded by the same rule everywhere it is read.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


TABLE_TIMEOUT_S = 5.0
"""A table read that blocks longer than this is unreadable, not worth waiting for.

The wake engine's hard-cap path reads the table *before* it kills the group (an escaped child
reparents once the root dies, so attribution must happen while the root is alive). An untimed
read therefore delays the kill by the read's own duration while the engine keeps emitting:
measured 2026-11-17 with a ``ps`` shim that slept 8 s, ``run_bounded`` raised its 2 s hard cap
at +10.02 s and the child wrote ~8 s more output. The network wake at 17:50Z the same day
emitted about 2.5 min past its 2100 s cap with the unit's pid alive 3 min longer, the same
shape (that instance was not instrumented, so its blocking read is inferred, not measured).
A timeout reads as UNKNOWN: None, never a guessed tree.
"""


def children_by_parent(timeout: float = TABLE_TIMEOUT_S) -> dict[int, list[int]] | None:
    """Child pids keyed by parent pid; None when the table is unreadable.

    None is not "no children": a caller that reads an unreadable table as an
    empty one acts on an observation it never got. The two are kept apart here
    so a sweep can skip what it cannot attribute and a liveness reader can say
    UNKNOWN instead of "childless" (wake engine cut at 600 s of silence on
    2026-11-17 while its bash job was still running). A blocked read counts as
    unreadable after ``timeout``, so a caller on a deadline is not held by it.
    """
    try:
        listing = subprocess.run(["ps", "-eo", "pid=,ppid="], capture_output=True, text=True,
                                 check=False, timeout=timeout)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        # A missing binary, an undecodable table or a read past its timeout is
        # unreadable input, not a caller error: the sweep must still reap what
        # it can attribute.
        return None
    if listing.returncode != 0:
        return None
    children: dict[int, list[int]] = {}
    for line in listing.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and all(field.isdigit() for field in fields):
            children.setdefault(int(fields[1]), []).append(int(fields[0]))
    return children


def cmdline_argv(pid: int) -> list[bytes] | None:
    """One process's ``/proc/<pid>/cmdline`` argv, or None when it cannot be read."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    return [part for part in raw.split(b"\0") if part] or None


def stat_ppid(pid: int) -> int | None:
    """The parent pid decoded from ``/proc/<pid>/stat``, or None when unreadable."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    # comm may contain spaces or ')' itself: the fields after the last ')' are state, ppid, ...
    tail = raw.rpartition(b")")[2].split()
    if len(tail) < 2 or not tail[1].isdigit():
        return None
    return int(tail[1])


def _persistent_omp_worker(pid: int) -> bool:
    """Whether pid is an OMP engine worker daemon (``omp __omp_worker_*``)."""
    argv = cmdline_argv(pid)
    if not argv:
        return False
    if argv[0].rsplit(b"/", 1)[-1] != b"omp":
        return False
    return any(arg.startswith(b"__omp_worker_") for arg in argv[1:])


def persistent_omp_worker(pid: int) -> bool:
    """Public decoder for the OMP engine-owned worker daemon check."""
    return _persistent_omp_worker(pid)


def pane_pids(raw: bytes | str) -> list[int]:
    """Pids from ``tmux list-panes -F '#{pane_pid}'`` output; junk is skipped."""
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    return [int(value) for value in text.split() if value.isdigit()]


def strict_pane_pids(raw: bytes | str) -> list[int] | None:
    """Pids from ``#{pane_pid}`` output, or None unless every token is a pid.

    Empty output and any non-numeric token are unreadable acquisition, not an
    empty server set; ``pane_pids`` silently drops junk, so it cannot tell.
    """
    text = raw.decode("ascii", "replace") if isinstance(raw, bytes) else raw
    tokens = text.split()
    if not tokens or not all(token.isdigit() for token in tokens):
        return None
    return [int(token) for token in tokens]


def window_names(raw: bytes | str) -> list[str]:
    """Window names from ``tmux list-windows -F '#{window_name}'`` output.

    One name per line; blank lines are unreadable input, not an empty name,
    so they are skipped rather than guessed.
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    return [line for line in text.splitlines() if line.strip()]


def owned_session_records(raw: bytes | str) -> list[tuple[str, str, str]]:
    """(session, server pid, owning home) from ``tmux list-sessions`` output.

    A fourth dialect: one session per line, three pipe-separated fields —
    the session name, the pid of the server hosting it, and the home recorded
    on the session's ownership option. Two sessions of the same plant can
    share one site home (a core session and a life-support session), so a
    consumer that needs *this home's* session cannot ask for a single name:
    it has to read which sessions name this home and pick among them.

    A malformed line yields no record rather than a guess, and a line whose
    owning home is empty is still returned with an empty home, because the
    session itself is the fact a reader may need even when its ownership
    option was never set.
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    records: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        fields = line.split("|")
        if len(fields) != 3:
            continue
        session, pid_text, owner = fields
        if not session.strip() or not pid_text.isdigit():
            continue
        records.append((session, pid_text, owner.strip()))
    return records


def pane_records(raw: str) -> list[tuple[str, str, int]]:
    """(session, window, pid) from ``tmux list-panes -a -F`` three-field output.

    The third dialect names session, window and pid, separated by ``|``.
    Internal consumers attribute each pane to the site hosting it: two sites
    render on one host and share every window name, so a window and pid alone
    cannot say which plant a suspect belongs to. Junk lines yield no record
    rather than a guess.
    """
    records: list[tuple[str, str, int]] = []
    for line in raw.splitlines():
        fields = line.split("|")
        if len(fields) != 3:
            continue
        session, window, pid_text = fields
        if not pid_text.isdigit():
            continue
        records.append((session, window, int(pid_text)))
    return records

def mind_pane_records(raw: str) -> list[tuple[str, str, int]]:
    """(session, window, pid) for pane .1 of each window from four-field output.

    The fourth dialect names session, window, pid and pane index, separated by
    ``|``. Only pane .1 is returned: ``_capture_mind_frame`` always captures
    ``.1``, so iterating all panes would yield two identical verdicts per window
    and overstate the window count. Junk lines yield no record rather than a
    guess.
    """
    records: list[tuple[str, str, int]] = []
    for line in raw.splitlines():
        fields = line.split("|")
        if len(fields) != 4:
            continue
        session, window, pid_text, pane_index = fields
        if pane_index != "1":
            continue
        if not pid_text.isdigit():
            continue
        records.append((session, window, int(pid_text)))
    return records


def git_log_entries(raw: str) -> list[dict]:
    """Newest-first ``{subject, role, files}`` entries from treadmill log output.

    ``SUBJECT:`` and ``ROLE:`` lines delimit metadata from the non-blank file
    names that follow. ``ROLE`` is the value of the ``Mishe-Role`` git trailer.
    Junk lines yield no entry rather than a guess; a subject with no files still
    records its empty file list so the caller can classify it.
    """
    entries: list[dict] = []
    subject: str | None = None
    role: str | None = None
    files: list[str] = []

    def flush() -> None:
        if subject is not None:
            entries.append({"subject": subject, "role": role, "files": list(files)})

    for line in raw.splitlines():
        if line.startswith("SUBJECT:"):
            flush()
            subject = line[len("SUBJECT:"):]
            role = None
            files = []
        elif line.startswith("ROLE:") and subject is not None:
            role = line[len("ROLE:"):].strip() or None
            files = []
        elif line.strip():
            files.append(line.strip())
    flush()
    return entries



def git_reflog_entries(raw: str) -> list[tuple[str, str]]:
    """Newest-first ``(sha, message)`` pairs from ``git reflog --format=%H %gs``.

    Each line is ``<sha> <message>``; the reflog records every HEAD movement,
    so a caller filters the messages it cares about. A line without both a sha
    and a non-blank message yields no entry rather than a guess, so the caller
    attributes only rewinds it can actually read.
    """
    entries: list[tuple[str, str]] = []
    for line in raw.splitlines():
        parts = line.split(" ", 1)
        if len(parts) != 2 or re.fullmatch(r"[0-9a-f]{40}", parts[0]) is None:
            continue
        if not parts[1].strip():
            continue
        entries.append((parts[0], parts[1].strip()))
    return entries


def git_path_names(raw: str) -> list[str]:
    """Path names from ``git diff-tree --no-commit-id --name-only -r`` output.

    One path per line; blank lines yield no path. The caller bounds how many
    it classifies, so an unbounded diff cannot make the reader slow.
    """
    return [line.strip() for line in raw.splitlines() if line.strip()]

def git_reachable_shas(raw: str) -> set[str]:
    """Commit ids reachable from a ref, from ``git rev-list <ref>`` output.

    One commit id per line. The set answers "is this commit still reachable
    from the ref", which a caller needs over a whole reflog window; a
    per-commit ``git merge-base --is-ancestor`` answers the same question at
    the cost of one git process per commit. A line that is not a commit id
    yields no entry rather than a guess, so a caller never treats a stray
    line as a reachable commit.
    """
    shas: set[str] = set()
    for line in raw.splitlines():
        sha = line.strip()
        if re.fullmatch(r"[0-9a-f]{40}", sha):
            shas.add(sha)
    return shas

def git_commit_parents(raw: str, shas: list[str]) -> dict[str, str | None] | None:
    """Map each dropped sha to its first parent (None for a root); None if any is missing.

    Input is ``git rev-list --parents --no-walk=unsorted <shas>`` output: one
    line per commit, ``<sha> [<parent> ...]``. A commit absent from the output
    makes the whole mapping None rather than being guessed as a root.
    """
    parents: dict[str, str | None] = {}
    for line in raw.splitlines():
        fields = line.split()
        if not fields or re.fullmatch(r"[0-9a-f]{40}", fields[0]) is None:
            continue
        parents[fields[0]] = fields[1] if len(fields) > 1 else None
    if any(sha not in parents for sha in shas):
        return None
    return {sha: parents[sha] for sha in shas}

def git_ancestry_count(raw: str) -> int:
    """Count distinct commit ids in ``git rev-list <shas> ^HEAD`` output (one per line)."""
    return len({line.strip() for line in raw.splitlines() if line.strip()})

_REVERT_NAMES_COMMIT = re.compile(r"This reverts commit ([0-9a-f]{40})")


def git_revert_named_shas(raw: str) -> list[str]:
    """Commit ids named by ``This reverts commit <sha>`` in ``git log --format=%H%x00%B%x01`` output.

    Each entry is a commit id, NUL, then the message, terminated by SOH. Only
    the full 40-character id a revert message carries is returned; a message
    that names no commit yields nothing, so a caller never invents a link.
    """
    names: list[str] = []
    for entry in raw.split("\x01"):
        if "\x00" not in entry:
            continue
        message = entry.split("\x00", 1)[1]
        names.extend(_REVERT_NAMES_COMMIT.findall(message))
    return names


def pane_commands(raw: str) -> list[tuple[str, str, str, str]]:
    """(session, pid, start_command, current_path) from a four-field pane table.

    The fourth dialect names the same session key, then the watcher pid, the
    command the pane started and the pane's working directory, separated by
    ``|``. A reader resolves a pane's import root from that command and pid, and
    resolves the same role name on two sites through the session that leads each
    record. Junk lines yield no record rather than a guess.
    """
    records: list[tuple[str, str, str, str]] = []
    for line in raw.splitlines():
        fields = line.split("|", 3)
        if len(fields) != 4:
            continue
        session, pid, start_command, current_path = fields
        if not pid.isdigit():
            continue
        records.append((session, pid, start_command, current_path))
    return records


def pane_windows(raw: str) -> list[tuple[str, str, str, str]]:
    """(window, index, dead, pid) from a four-field window table.

    The fifth dialect extends the window/index/dead triple with the pane's
    process id, so one sample carries both the window presence a caller checks
    and the pid whose live environment it reads. Junk lines, and rows whose pid
    is not decimal, yield no record rather than a guess.
    """
    records: list[tuple[str, str, str, str]] = []
    for line in raw.splitlines():
        fields = line.split()
        if len(fields) != 4:
            continue
        window, index, dead, pid = fields
        if not pid.isdigit():
            continue
        records.append((window, index, dead, pid))
    return records


def pane_environ_pythonpath(raw: bytes) -> list[str]:
    """PYTHONPATH components from a pane process's ``/proc/<pid>/environ`` bytes.

    The environment is NUL-separated ``KEY=VALUE`` fields; ``execve`` cannot
    carry a repeated key, so the first PYTHONPATH entry is the value the
    process runs with. Undecodable bytes are replaced, never guessed.
    """
    prefix = b"PYTHONPATH="
    for field in raw.split(b"\0"):
        if field.startswith(prefix):
            return field[len(prefix):].decode("utf-8", "replace").split(os.pathsep)
    return []


def read_pane_pythonpath(pid: str) -> list[str]:
    """PYTHONPATH components a pane process's live environment names.

    The pane's environment is what the process actually imported from: tmux
    adds the server global environment and any ``-e``/``respawn-pane``
    override at pane creation, neither of which a stored start command shows.
    A vanished or unreadable pid yields no components rather than a guess.
    """
    if not pid:
        return []
    try:
        raw = Path("/proc", pid, "environ").read_bytes()
    except OSError:
        return []
    return pane_environ_pythonpath(raw)
RELEASE_NAME = re.compile(r"releases/([0-9a-f]{40})(?![0-9a-f])")
"""A release directory name, as a process environment or unit text names it."""


def release_names(raw: bytes | str) -> list[str]:
    """Release directory names a process environment or unit text names.

    A live process names its release in ``PYTHONPATH`` and an installed unit in
    ``Environment``; both are external text, so the extraction lives at this
    boundary and the caller acts on the decoded names. Only a full 40-hex name is
    returned: a placeholder such as ``releases/0`` is not a release. Undecodable
    bytes are replaced, never guessed.
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    return sorted(set(RELEASE_NAME.findall(text)))

def read_pane_cwd(pid: str) -> str:
    """The pane process's ``/proc/<pid>/cwd`` as a path string.

    A long-lived outer view is started from its release directory, so its cwd
    names the code it actually imported even when no PYTHONPATH is set. A
    vanished, dead or unreadable process yields "" rather than a guess; the
    caller reports UNKNOWN, never a clean pass.
    """
    if not pid:
        return ""
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""

def read_pane_cmdline(pid: str) -> str:
    """The pane process's ``/proc/<pid>/cmdline`` as a single string.

    The pane pid is the process the launcher raised, so the cmdline says
    whether the pane runs a mind (``python -m mishe_tauftauf …``) or a
    plain shell that only carries a launcher's exported PYTHONPATH. A
    vanished or unreadable pid yields "" rather than a guess.
    """
    if not pid:
        return ""
    try:
        raw = Path("/proc", pid, "cmdline").read_bytes()
    except OSError:
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()

def read_cgroup_unit(pid: str) -> str:
    """The systemd unit a pid's cgroup names, or "" when unreadable.

    ``/proc/<pid>/cgroup`` carries one ``0::/path`` line for the unified
    hierarchy, whose last component is the systemd unit that owns the pid.
    The unit name is how a consumer attributes a process to the keeper or
    scope that raised it, so this decoder returns the last path component
    rather than the whole slice path. An unreadable pid, a non-``0::`` line
    or an empty path yields "" rather than a guess.
    """
    if not pid:
        return ""
    try:
        text = Path("/proc", pid, "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        fields = line.split(":")
        if len(fields) < 3 or fields[0] != "0" or not fields[2].startswith("/"):
            continue
        return fields[2].rsplit("/", 1)[-1]
    return ""


def belongs_to_session(unit: str, session: str) -> bool:
    """Whether a cgroup unit is one of ``session``'s own keeper units.

    A plant raises its session through one of two unit shapes, both prefixed
    with the session name: ``<session>-session.scope`` for the legacy scoped
    raise and ``<session>-session-<uuid>.service`` for the readiness-aware
    transient keeper. A unit belonging to a foreign session — a test's
    ``mishe-tauftauf-test-<id>-<uuid>-session-<uuid>.service`` keeper, for
    instance — holds the shared server while nothing restsarts it. The test
    lives here with the rest of the cgroup decoding so consumers compare
    decoded values instead of parsing unit text themselves.
    """
    if not unit or not session:
        return False
    prefix = session + "-session"
    if unit == prefix + ".scope":
        return True
    if not unit.startswith(prefix + "-") or not unit.endswith(".service"):
        return False
    uuid_part = unit[len(prefix) + 1:-len(".service")]
    return len(uuid_part) == 32 and all(c in "0123456789abcdef" for c in uuid_part)


def read_process_comm(pid: str) -> str:
    """The process's ``/proc/<pid>/comm`` name, or "" when unreadable.

    The kernel truncates comm to 15 bytes, so callers match prefixes rather
    than full argv words. A vanished pid yields "" rather than a guess.
    """
    if not pid:
        return ""
    try:
        return Path("/proc", pid, "comm").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def is_tmux_server(pid: str) -> bool:
    """Whether the pid is a tmux server process, by its own comm and cmdline.

    The server's comm is "tmux: server", so pgrep -x misses it and pgrep -f
    over-matches non-tmux wrappers whose arguments name a tmux session (rnsh
    wrapping `tmux new-session -A`). Both checks live here so callers never
    parse comm or cmdline inline.
    """
    if not pid:
        return False
    # Comm "tmux: server" names the server; "tmux: client" (an attach) and
    # wrappers (rnsh) are not servers even when their argv names new-session.
    if read_process_comm(pid) != "tmux: server":
        return False
    return "new-session" in read_pane_cmdline(pid)

def read_oom_score_adj(pid: str) -> str | None:
    """The process's ``/proc/<pid>/oom_score_adj`` value, stripped, or None.

    The kernel terminates the value with a newline; callers compare the
    stripped text so a shielded server reads exactly "-900". Unreadable pids
    yield None rather than a guess.
    """
    if not pid:
        return None
    try:
        return Path("/proc", pid, "oom_score_adj").read_text(
            encoding="utf-8", errors="replace").strip()
    except OSError:
        return None

def pane_root(component: str) -> str:
    """The import root a PYTHONPATH component names, without its ``src`` leaf.

    A release publishes ``<root>/src`` and a checkout the same leaf, while a
    pin names the root itself, so both dialects compare equal only after this
    normalization.
    """
    return component[:-4] if component.endswith("/src") else component


def expected_workload_slice(session: str) -> str | None:
    """Expected systemd slice for a session, or None when unrestricted."""
    if session == "mishe-life-support":
        return "mishe-lifeline.slice"
    if session.startswith("mishe-self-development-") or session.startswith("android-body"):
        return "mishe-plants.slice"
    return None


def expected_from_listing(stdout: str) -> dict[str, tuple[str, str]] | None:
    """Expected server placements from ``list-sessions -F "#{session_name}\\t#{pid}"``.

    Only sessions with a declared workload slice (``expected_workload_slice``)
    are judged; each label is ``session@pid`` and maps to ``(pid, slice)``. A line
    that is not ``name<TAB>digits`` makes the whole listing unreadable (None).
    """
    expected: dict[str, tuple[str, str]] = {}
    for line in stdout.splitlines():
        if not line.strip():
            continue
        name, sep, pid = line.rpartition("\t")
        if not sep or not name or not pid.isdigit():
            return None
        slice_name = expected_workload_slice(name)
        if slice_name is not None:
            expected[f"{name}@{pid}"] = (pid, slice_name)
    return expected


def is_mishe_slice(value: str | None) -> bool:
    """Whether ``value`` is a Mishe-managed slice name."""
    if not isinstance(value, str) or not value:
        return False
    return value in ("mishe-lifeline.slice", "mishe-plants.slice", "mishe-repair.slice", "mishe.slice")


def current_cgroup_slice() -> str | None:
    """Most specific mishe slice of this process, or None."""
    try:
        text = Path("/proc/self/cgroup").read_text()
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("0::"):
            continue
        parts = line[3:].split("/")
        for part in parts:
            if part.endswith(".slice") and part.startswith("mishe-"):
                return part
        for part in reversed(parts):
            if part.endswith(".slice"):
                return part
    return None


def read_cgroup_slice(pid: str) -> str | None:
    """Slice of ``pid``'s cgroup, or None when unreadable."""
    if not pid:
        return None
    try:
        text = Path("/proc", pid, "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if not line.startswith("0::"):
            continue
        parts = line[3:].split("/")
        for part in parts:
            if part.endswith(".slice") and part.startswith("mishe-"):
                return part
        for part in reversed(parts):
            if part.endswith(".slice"):
                return part
    return None


MANAGED_PLANT_SLICES = ("mishe-plants.slice", "mishe-lifeline.slice")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def server_containment(pid: str, cgroup_root: Path = CGROUP_ROOT) -> str | None:
    """Containment placement of a tmux server, replacing the retired -900 shield.

    ``contained:<slice>`` when the process's cgroup sits under a managed mishe
    slice (plants or lifeline) and a finite ``memory.max`` bounds it, on its own
    cgroup or on an ancestor up to and including that managed slice.
    ``uncontained:<path>`` when it sits outside those slices or no finite bound
    applies (``unbounded:<slice>``). None when the cgroup cannot be read, so the
    caller keeps the reading unknown rather than calling it contained.
    """
    path = read_cgroup_path(pid)
    if path is None:
        return None
    parts = [part for part in path.split("/") if part]
    managed = [part for part in parts if part in MANAGED_PLANT_SLICES]
    if not managed:
        return f"uncontained:{path}"
    slice_name = managed[-1]
    cut = max(index for index, part in enumerate(parts) if part == slice_name)
    # Walk from the server's own cgroup up to the managed slice, inclusive.
    # A finite bound anywhere on the path is positive evidence of containment.
    # "unbounded" needs every node read and showing "max"; a failed read could
    # hide a finite limit, so without one the bound is unknown (None).
    unreadable = 0
    for depth in range(len(parts), cut, -1):
        node = cgroup_root.joinpath(*parts[:depth])
        try:
            limit = (node / "memory.max").read_text(encoding="utf-8").strip()
        except OSError:
            unreadable += 1
            continue
        if limit.isdigit():
            return f"contained:{slice_name}"
        if limit != "max":  # garbled value: not a finite bound, not "max"
            unreadable += 1
    if unreadable:
        return None
    return f"unbounded:{slice_name}"


def is_blank_text(text: object) -> bool:
    """True when a render result is not a string or holds only whitespace."""
    return not isinstance(text, str) or not text.strip()


def placement_unshielded(placement: str) -> bool:
    """True when a ``server_containment`` placement is drift (uncontained or unbounded)."""
    return placement.startswith(("uncontained:", "unbounded:"))


def read_cgroup_path(pid: str) -> str | None:
    """The unified cgroup v2 path (``0::/...``) of ``pid``, or None when unreadable."""
    if not pid:
        return None
    try:
        text = Path("/proc", pid, "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("0::"):
            return line[3:]
    return None


def cgroup_unit_name(pid: str) -> str | None:
    """The systemd unit name of ``pid``'s cgroup, or None when it names no unit.

    The last path element of a unit's cgroup is the unit's own name
    (``.../mishe-wake@health.service``), so a scratch namespace with another
    prefix is still named right.
    """
    path = read_cgroup_path(pid)
    if not path:
        return None
    name = path.rsplit("/", 1)[-1]
    return name if name.endswith(".service") else None


def cgroup_dir(pid: str) -> Path | None:
    """The cgroup v2 directory of ``pid``, or None when it cannot be located."""
    path = read_cgroup_path(pid)
    if not path:
        return None
    return CGROUP_ROOT / path.lstrip("/")


def pane_field(raw: bytes | str) -> str:
    """Decode one tmux format-field value; empty is valid for absent fields."""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("tmux pane field is not UTF-8") from exc
    else:
        text = raw
    fields = text.split()
    if not fields:
        return ""
    if len(fields) != 1:
        raise ValueError("tmux pane field is not one value")
    return fields[0]


def launch_argv(raw: bytes | str) -> list[str]:
    """Decode tmux's pane_start_command as argv; malformed quoting is unknown."""
    import shlex

    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("tmux launch command is not UTF-8") from exc
    else:
        text = raw
    try:
        argv = shlex.split(text)
    except ValueError as exc:
        raise ValueError("tmux launch command has invalid quoting") from exc
    if not argv:
        raise ValueError("tmux launch command is empty")
    return argv

def decode_genome_pane_table(raw: bytes | str) -> list[tuple[str, str, str]]:
    """Decode ``#{pane_index}:#{pane_dead}:#{pane_pid}`` lines for the genome check.

    Each line is three colon-separated fields. Unreadable Unicode or a line
    not matching ``<index>:<dead>:<pid>`` is malformed input, not a guess,
    so the whole table is refused — the caller can then treat the sensor
    as UNKNOWN rather than claim no duplicate exists.
    """
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("genome pane table is not UTF-8") from exc
    else:
        text = raw
    records: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(":")
        if len(parts) != 3:
            raise ValueError(f"genome pane table has malformed line: {line!r}")
        idx, dead, pid = parts
        if not idx.isdigit() or dead not in ("0", "1") or not pid.isdigit():
            raise ValueError(f"genome pane table has non-numeric fields: {line!r}")
        records.append((idx, dead, pid))
    return records


SANDBOX_MARKERS = ("pytest-of-", "mishe-test-tmux")


def scan_sandbox_processes(
    slice_name: str = "mishe-lifeline.slice",
    proc_root: Path = Path("/proc"),
) -> tuple[list[dict], int]:
    """Processes in ``slice_name`` whose argv or cwd names a pytest sandbox.

    Returns ``(matches, unreadable)``. A match is a dict with ``pid``, ``cwd``
    and ``marker``. ``unreadable`` counts numeric pids whose cgroup, cmdline
    or cwd could not be read, so a caller reports UNKNOWN rather than a clean
    zero. A pid that vanishes mid-scan counts as unreadable too. A missing
    ``proc_root`` raises OSError: no observation is not an empty one.
    """
    matches: list[dict] = []
    unreadable = 0
    for entry in proc_root.iterdir():
        pid = entry.name
        if not pid.isdigit():
            continue
        try:
            cgroup = (entry / "cgroup").read_text(encoding="utf-8", errors="replace")
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            unreadable += 1
            continue
        if f"/{slice_name}/" not in cgroup:
            continue
        try:
            cwd = os.readlink(entry / "cwd")
        except OSError:
            cwd = ""
            unreadable += 1
        argv = cmdline.replace(b"\0", b" ").decode("utf-8", "replace")
        marker = next((m for m in SANDBOX_MARKERS if m in argv or m in cwd), None)
        if marker is not None:
            matches.append({"pid": int(pid), "cwd": cwd, "marker": marker})
    return matches, unreadable


def open_file_pids(path, *, proc_root=Path("/proc")) -> list[str] | None:
    """Pids holding ``path`` open, from ``/proc/<pid>/fd``; None when the table is unreadable.

    The kernel's own table is the same evidence ``lsof -t`` reports, without lsof walking
    every process's maps: measured 2026-12-16 on this host (536 processes), lsof took
    21-25 s while this scan took 0.01 s. A process that opened the file is found by the
    link target of its descriptors. An unreadable per-process entry is skipped (a process
    that exited mid-scan); an unreadable root is None, never an empty holder set.
    """
    target = os.path.realpath(path)
    pids = []
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            fds = os.scandir(Path(entry.path, "fd"))
        except OSError:
            continue
        with fds:
            for fd in fds:
                try:
                    if os.readlink(fd.path) == target:
                        pids.append(entry.name)
                        break
                except OSError:
                    continue
    return sorted(pids)


def ps_argv_by_pid(raw: str) -> dict[str, str]:
    """pid -> argv from ``ps -o pid=,args= -p <pids>`` output; malformed lines skipped."""
    argv = {}
    for line in raw.splitlines():
        fields = line.strip().split(None, 1)
        if fields and fields[0].isdigit():
            argv[fields[0]] = fields[1] if len(fields) > 1 else ""
    return argv

def process_start_seconds(stat: str, btime: str, ticks_per_s: int) -> float | None:
    """Epoch seconds a process started, from /proc/<pid>/stat and /proc/stat's btime line.

    Field 22 (starttime) counts clock ticks since boot and is stable across exec, so a
    caller can compare a lock holder's start with the wait instead of guessing which
    pid is one long wake. Unreadable or malformed text is UNKNOWN (None), never a guess.
    """
    try:
        fields = stat.rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        boot = next(int(line.split()[1]) for line in btime.splitlines()
                    if line.startswith("btime "))
    except (IndexError, ValueError, StopIteration):
        return None
    return boot + start_ticks / ticks_per_s


RELEASE_SCRIPT_REF = re.compile(r"releases/([0-9a-f]{40})/([A-Za-z0-9_.\-/]+)")
"""A release script path as a process cmdline names it: (release, relative path)."""
RELEASE_ROOT = re.compile(r"/releases/([0-9a-f]{40})(?:/|$)")
"""The release sha a directory path names, from its ``releases/<sha>`` component."""


def _under_releases_root(prefix: str, releases_root: str) -> bool:
    """Whether ``prefix`` (text before a ``releases/<sha>`` match) names that root.

    The prefix ends at the ``releases`` component, so it must end with the
    root's parent path. A prefix not ending there names another site (or no
    site, for a relative token) and is not attributed to this root.
    """
    parent = str(Path(releases_root.rstrip("/")).parent)
    return prefix.rstrip("/").endswith(parent)


def release_script_refs(
    raw: bytes | str, releases_root: str | None = None
) -> list[tuple[str, str]]:
    """(release sha, release-relative script path) pairs a cmdline names.

    A resident consumer started from a site release names that release and
    its script in argv (``.../releases/<sha>/tools/gigaam_worker.py``), so
    the pair identifies the code it loaded. This is the cmdline dialect of
    ``release_names``: only a full 40-hex release and a ``..``-free relative
    path are returned; other text is skipped, never guessed into a path.
    Undecodable bytes are replaced. With ``releases_root`` given, only refs
    under that absolute releases root count: a resident of another site on
    the same host names its own releases root, and its sha alone does not
    attribute it (or its files) to this site.
    """
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    refs: list[tuple[str, str]] = []
    for match in RELEASE_SCRIPT_REF.finditer(text):
        if releases_root is not None and not _under_releases_root(
            text[:match.start()], releases_root
        ):
            continue
        sha, rel = match.group(1), match.group(2).rstrip(".")
        if rel and ".." not in rel.split("/"):
            refs.append((sha, rel))
    return refs


def cwd_script_refs(
    cmdline: str, cwd: str | None, releases_root: str | None = None
) -> list[tuple[str, str]] | None:
    """(release sha, relative script) pairs a bare-script resident names by cwd.

    A process that ``cd``-ed into a release and runs ``python tools/x.py``
    names no release in argv; its cwd does. Only relative ``.py`` tokens of
    the cmdline are joined, so a cwd outside a release yields no refs.
    None means the cmdline names such a script while the cwd is unreadable:
    unknown evidence, never no resident. With ``releases_root`` given, a
    cwd naming a release under any other site's releases root yields no
    refs: that resident belongs to the other site, whose own pin governs it.
    """
    scripts = [token.rstrip(";,&|()") for token in cmdline.split()]
    scripts = [token for token in scripts
               if token.endswith(".py") and "/" in token and not token.startswith("/")]
    if not scripts:
        return []
    if cwd is None:
        return None
    root = RELEASE_ROOT.search(cwd)
    if root is None:
        return []
    if releases_root is not None and not _under_releases_root(
        cwd[:root.start()], releases_root
    ):
        return []
    sha = root.group(1)
    refs: list[tuple[str, str]] = []
    for token in scripts:
        rel = os.path.normpath(token.lstrip("./"))
        if rel != "." and ".." not in rel.split("/"):
            refs.append((sha, rel))
    return refs


def proc_cmdlines(root: Path = Path("/proc")) -> dict[int, str] | None:
    """pid -> cmdline string for every readable ``<root>/<pid>/cmdline``.

    None when ``root`` itself cannot be listed: an absent process table is
    unreadable evidence, not an empty one. A pid that vanishes mid-read is
    simply absent from the result.
    """
    try:
        entries = list(root.iterdir())
    except OSError:
        return None
    cmdlines: dict[int, str] = {}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        cmdlines[int(entry.name)] = raw.replace(b"\0", b" ").decode(
            "utf-8", "replace").strip()
    return cmdlines


def proc_cwds(root: Path = Path("/proc")) -> dict[int, str | None] | None:
    """pid -> working directory for every pid in ``<root>``, or None.

    A resident that ``cd``-ed into a release and then runs a bare script path
    (``python tools/worker.py``) names its release only here, so this is the
    cwd dialect of ``release_script_refs``. A pid whose link cannot be read
    (permission, or it vanished mid-walk) maps to None rather than being
    dropped: an unreadable cwd is unknown evidence, not an absent process.
    None from the whole call means ``root`` itself cannot be listed.
    """
    try:
        entries = list(root.iterdir())
    except OSError:
        return None
    cwds: dict[int, str | None] = {}
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            cwds[int(entry.name)] = os.readlink(entry / "cwd")
        except OSError:
            cwds[int(entry.name)] = None
    return cwds

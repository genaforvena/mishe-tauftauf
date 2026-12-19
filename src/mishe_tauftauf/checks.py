from __future__ import annotations

import fcntl
import os
import shlex
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .observations import validate_slug

# Same file, same non-blocking flock as seed_culture_views._under_health_lock: every writer of
# observations/health must serialise through it, so a manual `check health` cannot interleave with
# the detached producer. tests/test_checks_health_lock.py pins the two names together.
HEALTH_REFRESH_LOCK = "health.refresh.lock"


class HealthPublishBusy(RuntimeError):
    """Another writer holds the health publish lock; the check is refused, not queued."""


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def loaded_commit(home: Path) -> str:
    """The commit of the release ``runtime/current`` resolves to, or ``unknown``.

    Releases are named by commit sha, so the resolved directory name is the commit whose
    bytes the producers run. A check row carries it so a failure names the release it measured.
    """
    try:
        name = (Path(home) / "runtime" / "current").resolve().name
    except OSError:
        return "unknown"
    is_sha = len(name) == 40 and all(c in "0123456789abcdef" for c in name)
    return name if is_sha else "unknown"


def resolve_program(argv: list[str]) -> list[str]:
    """The program a check runs, with a script in the caller's directory found by name.

    ``signal run`` already resolves a relative path-like program against the caller's cwd; a
    bare name was PATH-only, so ``mishe check SLUG weeds-check.sh`` with the script sitting in
    the current directory wrote ``launch: failed``, ``exit: 127`` (novice round 6, 2026-12-19:
    a newcomer following the book got 127 for a file they could see). A bare name that exists
    in the cwd is made absolute; anything else keeps PATH lookup, and nothing is ever searched
    recursively. A bare name found nowhere is left alone, so the failure still names what was
    asked for.
    """
    if not argv:
        return argv
    name = argv[0]
    if os.sep in name:
        if os.path.isabs(name) or not os.path.exists(name):
            return argv
        return [os.path.abspath(name), *argv[1:]]
    local = Path(name)
    if local.is_file() and os.access(local, os.X_OK):
        return [os.path.abspath(name), *argv[1:]]
    return argv


def run_check(home: Path, slug: str, argv: list[str]) -> Path:
    validate_slug(slug)
    if not argv:
        raise ValueError("check requires a program after --")
    argv = resolve_program(argv)
    started = stamp()
    commit = loaded_commit(home)
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True)
        code = result.returncode
        stdout = result.stdout.decode("utf-8", "replace")
        stderr = result.stderr.decode("utf-8", "replace")
        launch = "ok"
    except OSError as exc:
        code = 127
        stdout = ""
        stderr = str(exc)
        launch = "failed"
    ended = stamp()
    report = (
        f"check: {shlex.join(argv)}\n"
        f"started: {started}\nended: {ended}\ncommit: {commit}\nlaunch: {launch}\nexit: {code}\n"
        "stdout:\n" + stdout + ("" if stdout.endswith("\n") or not stdout else "\n") +
        "stderr:\n" + stderr + ("" if stderr.endswith("\n") or not stderr else "\n")
    )
    directory = home / "observations"
    directory.mkdir(parents=True, exist_ok=True)
    if slug != "health":
        return _publish(directory, slug, report)
    lock_path = directory / HEALTH_REFRESH_LOCK
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HealthPublishBusy("health publish lock held elsewhere; observations/health not written") from exc
        return _publish(directory, slug, report)


def _publish(directory: Path, slug: str, report: str) -> Path:
    fd, temporary = tempfile.mkstemp(prefix=f".{slug}.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(report)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        destination = directory / slug
        os.replace(temporary, destination)
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return destination
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass

#!/usr/bin/env python3
"""Detector: the local Inkling route answers a real completion within a short deadline.

Why: on 2026-11-27 an inkling-local pub wake went silent from about 18:51:27 (last stream entry) and was only cut
at 18:54:32 by the 1800 s engine cap, after "no output for 180s". The Inkling proxy logged no TimeoutError for
that hang, so inkling-upstream-timeout could not see it, and /v1/models and /health stayed 200 the whole time.
Only a real inference request exposes a route that accepts connections and then never produces tokens.

It asks the proxy what it is doing first (GET /activity), because a completion of its own costs a running wake:
the route serves one request at a time, and a second conversation evicts the wake's cached context. Busy and
producing, or an agent answered within the last 15 minutes, is GREEN; busy and silent past the limit is RED.
Only an otherwise idle route (or a proxy without /activity) gets one tiny completion (max_tokens 4) with a
deadline well under the 180 s silence watchdog.

Exit status:
  0  completion returned in time with a choice, both shims parse a nameless tool, and a file written before the process started or promoted by a later symlink repoint (GREEN)
  2  no answer in time, a refused connection, a non-200 reply, a shim crash, or an in-place rewrite after the process started (RED)
  3  undecidable: the reply body is not a chat completion, a shim cannot be read, or the running bytes cannot be verified (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import stat
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
import subprocess


DEFAULT_URL = "http://127.0.0.1:8081/v1/chat/completions"
DEFAULT_MODEL = "inkling-2-mini"
DEFAULT_DEADLINE = 20.0
DEFAULT_UPSTREAM_HEALTH = "http://127.0.0.1:8080/health"
SILENT_LIMIT_S = 170.0   # a full re-read of a large prompt is silent for about 90 s
RECENT_REPLY_S = 900.0
# The model server's own log. A prefill of a long compaction prompt (18k+ tokens, 2026-11-29) keeps the proxy
# quiet for 400 s+ while the server logs prefill progress; that is work, not a hang.
SERVER_LOG = os.environ.get("INKLING_SERVER_LOG", "/var/tmp/inkling2/server.log")
# The tracked shim beside this check (or INKLING_PROXY_SOURCE when set) is not the unit's ExecStart: the live
# user unit runs /var/tmp/inkling2/proxy.py, which the release does not install. Check both before calling the
# route healthy. Review of release d5f0174 found that a nameless declared tool raised TypeError in sorted(...,
# key=len) before the reply reached a client.

PROXY_START_TOLERANCE_S = 2.0

def resolve_live_proxy() -> tuple[str, float | None]:
    """Path the unit runs and when its process started, for the shim guards.

    Drills override with INKLING_LIVE_PROXY and INKLING_PROXY_STARTED. Otherwise resolve both from the unit's
    ExecStart and its MainPID's own start time in /proc, so a cutover that changes either is observed
    instead of the stale /var/tmp copy. Falls back to the legacy path with an unknown start time when the
    process start time cannot be read.

    The start time comes from the process, not from ExecMainStartTimestamp: the delivery path repoints
    runtime/current (an atomic symlink swap) without restarting the unit, so the file at ExecStart is
    rewritten after the process started while the running bytes never change. systemd's timestamp is
    also wall-clock and only second-granular, so a promotion inside the same second is indistinguishable
    from a stale restart.
    """
    override = os.environ.get("INKLING_LIVE_PROXY")
    if override:
        raw_start = os.environ.get("INKLING_PROXY_STARTED")
        try:
            started = float(raw_start) if raw_start else None
        except ValueError:
            started = None
        return override, started
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", "-p", "ExecStart", "-p", "MainPID",
             "inkling-proxy.service"],
            capture_output=True, text=True, timeout=5.0,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "/var/tmp/inkling2/proxy.py", None
    path = "/var/tmp/inkling2/proxy.py"
    pid = "0"
    for token in out.split():
        if token.endswith(".py"):
            path = token
            break
    for line in out.splitlines():
        if line.startswith("MainPID="):
            pid = line.split("=", 1)[1].strip()
            break
    return path, process_started(pid)


def process_started(pid: str) -> float | None:
    """When the running process began, from its own start time against boot time, or None.

    Mirrors checks/guard-bytes-drift.py's _process_started: field 22 of /proc/<pid>/stat in clock ticks
    after /proc/stat's btime. None when the pid is absent or unreadable, so the freshness guard reports
    UNKNOWN rather than asserting a start time it does not have.
    """
    if not pid.isdecimal() or int(pid) <= 0:
        return None
    try:
        raw = (Path("/proc") / pid / "stat").read_text()
        start_ticks = int(raw.rsplit(") ", 1)[1].split()[19])
        boot_line = next(row for row in (Path("/proc") / "stat").read_text().splitlines()
                         if row.startswith("btime "))
        boot_time = int(boot_line.split()[1])
        ticks = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    return boot_time + start_ticks / ticks


def resolve_live_proxy_path() -> str:
    """Path the unit actually runs, for callers that need only the path."""
    return resolve_live_proxy()[0]


PROXY_SOURCE = os.environ.get("INKLING_PROXY_SOURCE")
LIVE_PROXY, LIVE_PROXY_STARTED = resolve_live_proxy()

def server_log_age(path: str | None = None) -> float | None:
    """Seconds since the model server last wrote its log, or None when the log cannot be read."""
    try:
        return max(0.0, time.time() - os.stat(path or SERVER_LOG).st_mtime)
    except OSError:
        return None

SHIM_GUARD_TIMEOUT_S = 5.0

# The shim is loaded and exercised in a child interpreter so the 5 s bound is enforced by the parent:
# an in-process exec_module on a hung import would hold the whole probe until the duty timeout.
_SHIM_GUARD_CHILD = r'''
import importlib.util, json, sys
source = sys.argv[1]
try:
    spec = importlib.util.spec_from_file_location("_inkling_proxy_guard", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    content, calls = module.parse_calls("hello", {"bash", None})
    print(json.dumps({"kind": "ok", "content": content, "calls": len(calls)}))
except (OSError, ValueError, SyntaxError, ImportError, AttributeError) as exc:
    print(json.dumps({"kind": "unreadable", "error": str(exc)}))
except TypeError as exc:
    print(json.dumps({"kind": "type", "error": str(exc)}))
'''


def shim_guard(path: str | None = None) -> tuple[str, str] | None:
    """Judge a shim's nameless-tool path without spending a completion or evicting a wake's context.

    Bounds the whole shim load and call to SHIM_GUARD_TIMEOUT_S (5 s) in a child interpreter: a hung
    import on this shim must not spend the check's timeout budget before the route is judged. A
    timeout is UNKNOWN, not a silent pass.
    """
    source = path or PROXY_SOURCE or str(Path(__file__).resolve().parent.parent / "tools" / "inkling_proxy.py")
    try:
        # Popen, not run: the probe's other subprocess calls are the ones tests stub, and this guard must not be.
        proc = subprocess.Popen([sys.executable, "-c", _SHIM_GUARD_CHILD, source],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        return "UNKNOWN", f"shim unreadable for the nameless-tool check: {exc}"
    try:
        stdout, stderr = proc.communicate(timeout=SHIM_GUARD_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        return "UNKNOWN", f"shim load exceeded {SHIM_GUARD_TIMEOUT_S:g} s for the nameless-tool check"
    lines = stdout.strip().splitlines()
    try:
        result = json.loads(lines[-1]) if lines else {}
    except ValueError:
        result = {}
    kind = result.get("kind")
    if kind == "unreadable":
        return "UNKNOWN", f"shim unreadable for the nameless-tool check: {result.get('error')}"
    if kind == "type":
        return "RED", f"nameless declared tool crashes the shim: {result.get('error')}"
    if kind != "ok":
        tail = (stderr or "").strip().splitlines()[-1:] or ["no output"]
        return "UNKNOWN", f"shim check child failed (exit {proc.returncode}): {tail[0]}"
    if result.get("content") != "hello" or result.get("calls") != 0:
        return "RED", "nameless declared tool changed the shim reply"
    return None

def repointed_after_start(path: str, written: float, tolerance: float = PROXY_START_TOLERANCE_S) -> str | None:
    """A symlink component replaced at or after `written`, or None.

    Delivery writes a release, renames it into place, then atomically repoints `runtime/current`. That
    replacement gives the symlink a new mtime; the running unit keeps the bytes it imported at start,
    so a file reached through a later repoint is the next start's code, not stale running code. A file
    rewritten after the repoint is strictly newer than the link and stays RED. Equality counts as a
    promotion: a release write and its repoint can share one filesystem timestamp tick.
    """
    target = Path(path).absolute()
    for ancestor in (target, *target.parents):
        try:
            info = os.lstat(ancestor)
        except OSError:
            continue
        if stat.S_ISLNK(info.st_mode) and info.st_mtime >= written + tolerance:
            return str(ancestor)
    return None


def shim_freshness(path: str, started: float | None) -> tuple[str, str] | None:
    """Is a shim rewritten in place after the process started, leaving older code running?

    A file mtime newer than the process start is excused only when a symlink component was repointed
    after that file was written: a delivery promotion swaps in the next start's code without touching
    the bytes this process loaded. A rewrite after the repoint is still stale running code. The process
    start comes from /proc (see resolve_live_proxy); without one the running bytes stay UNKNOWN.
    """
    if started is None:
        return "UNKNOWN", f"proxy start time unavailable; running shim bytes unverified at {path}"
    try:
        written = os.stat(path).st_mtime
    except OSError as exc:
        return "UNKNOWN", f"cannot stat running shim {path}: {exc}"
    if written <= started + PROXY_START_TOLERANCE_S:
        return None
    if repointed_after_start(path, written, tolerance=0.0):
        return None
    return "RED", (f"shim at {path} written {written - started:.0f}s after the proxy started; "
                   "restart the unit")


def from_activity(url: str, deadline: float) -> tuple[str, str] | None:
    """A verdict from what the proxy is already doing, or None when only a real completion can tell."""
    target = url.split("/v1/", 1)[0] + "/activity"
    try:
        with urllib.request.urlopen(target, timeout=min(deadline, 5.0)) as resp:
            doc = json.loads(resp.read().decode())
        busy, quiet, since = doc["busy"], doc["quiet_s"], doc["since_agent_reply_s"]
        if busy:
            if float(quiet) >= SILENT_LIMIT_S:
                # Silent at the proxy but the server still logs progress: a long prefill, GREEN.
                # A hung server writes nothing, so it stays RED (the 2026-11-27 failure mode).
                age = server_log_age()
                if age is not None and age < SILENT_LIMIT_S:
                    return "GREEN", (f"busy in a long prefill: proxy quiet {float(quiet):.0f}s, "
                                     f"server log written {age:.0f}s ago")
                log = "server log unreadable" if age is None else f"server log idle {age:.0f}s"
                return "RED", f"busy and silent for {float(quiet):.0f}s ({log})"
            return "GREEN", f"busy, last output {float(quiet):.0f}s ago"
        if since is not None and float(since) < RECENT_REPLY_S:
            return "GREEN", f"answered an agent {float(since):.0f}s ago; not pinging, to keep its cached context"
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def upstream_refused(health_url: str, deadline: float) -> str | None:
    """A free liveness read of the model server behind the proxy; a reason string when it is down, else None.

    Why: the proxy keeps answering /activity while its upstream model server is dead, and the activity shortcut
    trusts a recent agent reply (or busy output) and never reaches the upstream. On 2026-11-29 the upstream was
    down about 01:19-01:22Z and this probe stayed GREEN. A GET /health costs no completion and evicts no context.
    """
    try:
        with urllib.request.urlopen(health_url, timeout=min(deadline, 5.0)) as resp:
            resp.read()
            return None
    except urllib.error.HTTPError as exc:
        return f"upstream health HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return f"upstream health unreachable: {getattr(exc, 'reason', exc)}"


def probe(url: str, model: str, deadline: float, upstream_health: str | None = DEFAULT_UPSTREAM_HEALTH) -> tuple[str, str]:
    """Return (verdict, detail) with verdict in {"GREEN", "RED", "UNKNOWN"}."""
    guard = shim_guard()
    if guard:
        return guard
    if Path(LIVE_PROXY).is_file():
        guard = shim_guard(LIVE_PROXY)
        if guard:
            return guard
        stale = shim_freshness(LIVE_PROXY, LIVE_PROXY_STARTED)
        if stale:
            return stale
    if upstream_health:
        down = upstream_refused(upstream_health, deadline)
        if down:
            return "RED", down
    seen = from_activity(url, deadline)
    if seen:
        return seen
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 4,
        "stream": False,
    }).encode()
    req = urllib.request.Request(url, data=body, headers={"content-type": "application/json"}, method="POST")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=deadline) as resp:
            status = resp.status
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        return "RED", f"HTTP {exc.code} from the local route after {time.monotonic() - started:.1f}s"
    except (socket.timeout, TimeoutError):
        return "RED", f"no completion within {deadline:.0f}s (route silent)"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            return "RED", f"no completion within {deadline:.0f}s (route silent)"
        return "RED", f"connection failed: {exc.reason}"
    elapsed = time.monotonic() - started
    if status != 200:
        return "RED", f"HTTP {status} after {elapsed:.1f}s"
    try:
        doc = json.loads(raw.decode())
        choices = doc["choices"]
        if not isinstance(choices, list) or not choices:
            raise KeyError("choices")
    except (ValueError, KeyError, TypeError, UnicodeError):
        return "UNKNOWN", f"200 after {elapsed:.1f}s but the body is not a chat completion"
    return "GREEN", f"completion in {elapsed:.1f}s"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--deadline", type=float, default=DEFAULT_DEADLINE)
    parser.add_argument("--upstream-health", default=DEFAULT_UPSTREAM_HEALTH,
                        help="model server health URL checked first ('' to skip)")
    args = parser.parse_args(argv)
    verdict, detail = probe(args.url, args.model, args.deadline, args.upstream_health or None)
    print(f"inkling-inference-probe: {verdict} {detail}")
    return {"GREEN": 0, "RED": 2}.get(verdict, 3)


if __name__ == "__main__":
    sys.exit(main())

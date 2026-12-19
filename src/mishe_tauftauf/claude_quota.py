"""Acquire subscription quota from the native client.

``/usage`` is free but can omit its window lines; then one minimal Haiku call is made
and the quota windows are read from the rate limit event the client reports for it.
"""
import fcntl
import os
from pathlib import Path
import subprocess
import time
import uuid

from .claude_quota_text import (CLAUDE_HISTORY, FIVE_HOUR_PENDING, NO_WINDOW_LINES, append_history,
                                read_rate_limit_event, read_usage)
from .state_files import read_json, write_json


def collect(home, *, now=None, runner=subprocess.run):
    root = Path(home) / "operator/budget"
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".native-quota.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        at = time.time() if now is None else now
        evidence_path = root / "native-evidence" / (str(time.time_ns()) + "-" + uuid.uuid4().hex + ".json")
        path = root / "claude-native-quota.json"
        evidence = dict(at=at, command="claude native /usage", source="claude-native-usage")
        try:
            evidence["previous"] = read_json(path)
        except (OSError, ValueError) as exc:
            evidence["previous_error"] = str(exc)
            # Preserve malformed bytes as well as their diagnosis.
            evidence["previous_raw"] = path.read_text(errors="replace")
        try:
            command = ["claude", "-p", "/usage", "--model", "claude-haiku-5-5", "--tools", "",
                       "--max-turns", "1", "--output-format", "json", "--no-session-persistence",
                       "--setting-sources", "project,local", "--settings", '{"disableAllHooks":true}']
            env = dict(os.environ, TZ="UTC", LC_ALL="C.UTF-8", DISABLE_AUTOUPDATER="1")
            completed = runner(command, env=env, capture_output=True, text=True, timeout=45,
                               cwd=Path(home).parent)
            evidence.update(code=completed.returncode, stdout=completed.stdout, stderr=completed.stderr)
            if completed.returncode:
                raise ValueError("native usage command failed")
            pending = None
            try:
                result = read_usage(completed.stdout, now=at)
            except ValueError as exc:
                if str(exc) != NO_WINDOW_LINES:
                    raise
                probe_needed = True
            else:
                # Right after a 5h reset /usage prints "0% used" with no reset clause. Do not
                # trust it as 0%; one minimal stream-json call reports the server's rate-limit
                # window (the same probe used when the window lines are absent). Without it the
                # account stays STALE until the first routed call, holding budget RED and
                # blocking claude routing for 10-40 min at every reset boundary.
                probe_needed = (result.get("state") == "UNKNOWN"
                                and result.get("error") == FIVE_HOUR_PENDING)
                if probe_needed:
                    pending = result
            if probe_needed:
                probe = ["claude", "-p", "Reply: ok", *command[3:]]
                probe[probe.index("json")] = "stream-json"
                try:
                    probed = runner([*probe, "--verbose"], env=env, capture_output=True, text=True,
                                    timeout=45, cwd=Path(home).parent)
                    evidence.update(probe_code=probed.returncode, probe_stdout=probed.stdout,
                                    probe_stderr=probed.stderr)
                    # A refused call still reports its windows, so the exit code is not required.
                    result = read_rate_limit_event(probed.stdout, now=at)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    if pending is None:
                        raise
                    evidence["probe_error"] = str(exc)
                    result = pending
            if result["state"] == "FRESH":
                # An UNKNOWN sample (window just reset) has no five_hour value to log.
                append_history(root / CLAUDE_HISTORY, result)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            if isinstance(exc, subprocess.TimeoutExpired):
                evidence["stdout"] = str(exc.output or "")
                evidence["stderr"] = str(exc.stderr or "")
            result = dict(state="UNKNOWN", source="claude-native-usage", observed_at=at,
                          error=str(exc))
        result["evidence"] = str(evidence_path.relative_to(Path(home)))
        evidence["result"] = result
        # Preserve original evidence before replacing current observations. A
        # failure publishes no windows: the existing budget view fails closed.
        write_json(evidence_path, evidence)
        write_json(path, result)
        return result

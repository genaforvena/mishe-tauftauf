#!/usr/bin/env python3
"""Detector: the local Nanbeige route answers a real completion within a short deadline.

Replaces the three Inkling detectors (server-exits, upstream-timeout, inference-probe), retired 2026-12-09 with
the Inkling model. The coverage they gave is kept for the local engine: a route that accepts connections and
then never produces tokens, a server unit that failed, and a completion reply that is not a chat completion.

The GPU has one big tenant at a time. When `gpu-tenant.sh status` says the Nanbeige unit is inactive (leased to
the owner's fine-tune or stopped on purpose) and the unit is not failed, the probe is GREEN with that reason.

Exit status:
  0  a completion came back in time with a choice, or the route is intentionally leased away (GREEN)
  2  refused connection, no answer before the deadline, a non-200 reply, or a failed unit (RED)
  3  undecidable: the reply body is not a chat completion, or the GPU lease status cannot be read (UNKNOWN)
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8082/v1/chat/completions"
DEFAULT_MODEL = "nanbeige-4.3-3b"
DEFAULT_DEADLINE = 20.0
UNIT = "nanbeige-server.service"
GPU_TENANT = os.environ.get(
    "LOCAL_ENGINE_GPU_TENANT",
    os.path.expanduser("~/finest-tunes/.mishe-tauftauf/operator/gpu-tenant.sh"),
)


def unit_state(unit: str) -> tuple[str, str]:
    """(ActiveState, Result) of a user unit; ('unknown', '') when systemctl cannot say."""
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", "-p", "ActiveState", "-p", "Result", unit],
            capture_output=True, text=True, timeout=5.0,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "unknown", ""
    fields = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return fields.get("ActiveState", "unknown"), fields.get("Result", "")


def leased_away() -> tuple[bool | None, str]:
    """True when gpu-tenant says the Nanbeige unit is not running; None when the status cannot be read."""
    try:
        out = subprocess.run([GPU_TENANT, "status"], capture_output=True, text=True, timeout=10.0).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None, "gpu-tenant status unreadable"
    for token in out.split():
        if token.startswith("nanbeige-server="):
            return token.split("=", 1)[1] != "active", out.strip()
    return None, f"no nanbeige-server field in gpu-tenant status: {out.strip()!r}"


def probe(url: str, model: str, deadline: float) -> tuple[int, str]:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": "Reply with the word ok."}],
        "max_tokens": 4,
        "stream": False,
    }).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=deadline) as response:
            status = response.status
            raw = response.read()
    except socket.timeout:
        return 2, f"no answer in {deadline:.0f}s"
    except urllib.error.HTTPError as exc:
        return 2, f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.timeout) or "timed out" in str(reason):
            return 2, f"no answer in {deadline:.0f}s"
        return 2, f"route unreachable: {reason}"
    elapsed = time.monotonic() - started
    if status != 200:
        return 2, f"non-200 reply: {status}"
    try:
        parsed = json.loads(raw)
        choice = parsed["choices"][0]
        _ = choice.get("message", choice)
    except (ValueError, KeyError, IndexError, TypeError):
        return 3, "reply body is not a chat completion"
    return 0, f"completion in {elapsed:.1f}s"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--deadline", type=float, default=DEFAULT_DEADLINE)
    args = parser.parse_args(argv)

    active, result = unit_state(UNIT)
    if active == "unknown":
        print("local-engine-probe: UNKNOWN systemctl cannot read the unit")
        return 3
    if active == "failed" or result not in ("", "success"):
        print(f"local-engine-probe: RED {UNIT} failed (Result={result or '?'})")
        return 2
    if active != "active":
        leased, detail = leased_away()
        if leased:
            print(f"local-engine-probe: GREEN {UNIT} {active}; GPU leased away ({detail})")
            return 0
        if leased is None:
            print(f"local-engine-probe: UNKNOWN {UNIT} {active}; {detail}")
            return 3
        print(f"local-engine-probe: RED {UNIT} {active} but the GPU is not leased away")
        return 2

    code, detail = probe(args.url, args.model, args.deadline)
    verdict = {0: "GREEN", 2: "RED", 3: "UNKNOWN"}[code]
    print(f"local-engine-probe: {verdict} {detail}")
    return code


if __name__ == "__main__":
    sys.exit(main())

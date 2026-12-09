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
MAGNITUDE_UNIT = "magnitude-server.service"
MAGNITUDE_HEALTH_URL = "http://127.0.0.1:10100/health"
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


def nanbeige_verdict(args) -> tuple[int, str]:
    active, result = unit_state(UNIT)
    if active == "unknown":
        return 3, "UNKNOWN systemctl cannot read the unit"
    if active == "failed" or result not in ("", "success"):
        return 2, f"RED {UNIT} failed (Result={result or '?'})"
    if active != "active":
        leased, detail = leased_away()
        if leased:
            return 0, f"GREEN {UNIT} {active}; GPU leased away ({detail})"
        if leased is None:
            return 3, f"UNKNOWN {UNIT} {active}; {detail}"
        return 2, f"RED {UNIT} {active} but the GPU is not leased away"
    code, detail = probe(args.url, args.model, args.deadline)
    return code, f"{ {0: 'GREEN', 2: 'RED', 3: 'UNKNOWN'}[code] } {detail}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--deadline", type=float, default=DEFAULT_DEADLINE)
    parser.add_argument("--no-magnitude", action="store_true", help="skip the Magnitude server check")
    parser.add_argument("--magnitude-url", default=MAGNITUDE_HEALTH_URL)
    args = parser.parse_args(argv)

    code, line = nanbeige_verdict(args)
    print(f"local-engine-probe: {line}")
    if not args.no_magnitude:
        mcode, mline = magnitude_verdict(args.magnitude_url, args.deadline)
        print(f"local-engine-probe: {mline}")
        code = max(code, mcode, key=_SEVERITY.__getitem__)
    return code


_SEVERITY = {0: 0, 3: 1, 2: 2}
"""GREEN < UNKNOWN < RED: the worst verdict of the local engines decides the duty."""


def magnitude_verdict(url: str, deadline: float) -> tuple[int, str]:
    """The Magnitude server on the same host (magnitude-server.service, OpenAI-compatible, loopback).

    Magnitude loads a model only when the GPU has room, so an inactive unit or an idle server with no
    model is GREEN (leased), like the Nanbeige route. An active unit must answer its /health endpoint with
    HTTP 200 and a JSON body inside the deadline; anything else while active is RED.
    """
    active, result = unit_state(MAGNITUDE_UNIT)
    if active == "unknown":
        return 3, f"UNKNOWN {MAGNITUDE_UNIT} systemctl cannot read the unit"
    if active == "failed" or result not in ("", "success"):
        return 2, f"RED {MAGNITUDE_UNIT} failed (Result={result or '?'})"
    if active != "active":
        return 0, f"GREEN {MAGNITUDE_UNIT} {active}; leased or not started"
    try:
        with urllib.request.urlopen(url, timeout=deadline) as response:
            status = response.status
            raw = response.read()
    except socket.timeout:
        return 2, f"RED {MAGNITUDE_UNIT} active, /health no answer in {deadline:.0f}s"
    except urllib.error.HTTPError as exc:
        return 2, f"RED {MAGNITUDE_UNIT} active, /health HTTP {exc.code}"
    except urllib.error.URLError as exc:
        return 2, f"RED {MAGNITUDE_UNIT} active, /health unreachable: {exc.reason}"
    if status != 200:
        return 2, f"RED {MAGNITUDE_UNIT} active, /health non-200: {status}"
    try:
        tag = json.loads(raw).get("state", {}).get("_tag", "?")
    except (ValueError, AttributeError):
        return 3, f"UNKNOWN {MAGNITUDE_UNIT} /health body is not JSON"
    return 0, f"GREEN {MAGNITUDE_UNIT} active, /health 200 state={tag}"


if __name__ == "__main__":
    sys.exit(main())

"""omp as a one-shot engine: ``omp --print --no-session`` reading the dossier file."""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import engine_boundary, engine_process
from .model_policy import refuse_banned_model
from .claude_error_text import reset_at
from .router_text import RETRY_START, model_provider, stream_events
from .engine_errors import EngineExhausted, EngineRateLimited, EngineRejected, EngineTimeout


# omp's own default thinking is high: a wake on longcat-2.5-free spent 19k thinking deltas against 165 of text
# and ran out its 1800 s (pub, 2026-11-09). A wake is agentic work in small steps: think a little, act more.
DEFAULT_THINKING = "low"
THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max", "auto")
FIRST_OUTPUT_S = 120.0
"""How long a wake waits for the model's first provider event before the run is cut (operator DM 299288)."""

PROVIDER_EVENT_TYPES = frozenset({"text_start", "thinking_start", "toolcall_start"})
"""The ``assistantMessageEvent`` kinds that mean the provider is producing output."""


SUBAGENT_CAP = 4
"""Subagents one wake may run at once. omp's default is ``task.maxConcurrency`` 32, and this
engine spawns a subagent per task, each a full omp process (~37 MiB anon): a genome wake with
35 of them spent the unit's 2G MemoryMax and was OOM-killed as a group at 2026-12-15 09:36Z
(evidence: SITE_HOME/walls/discover-evidence-20261215T2340Z.md). Four keeps a parallel batch
useful while the engine tree stays far under MemoryMax=2G. Re-measure the unit's
``memory.peak`` before changing it."""


def overlay_file() -> Path:
    """The per-run omp config overlay that caps wake subagents (shipped beside this module)."""
    return Path(__file__).with_name("wake_omp_overlay.yml")


def command(model: str | None, cwd: Path, prompt_file: Path, thinking: str | None = None) -> list[str]:
    level = thinking if thinking in THINKING_LEVELS else DEFAULT_THINKING
    # The overlay is scoped to this process: the shared ~/.omp/agent/config.yml also serves the
    # human's interactive omp, so the cap must not be written there.
    cmd = ["omp", "--config", str(overlay_file()), "--print", "--no-session", "--no-extensions",
           "--approval-mode", "yolo",
           "--mode", "json", "--thinking", level, "--cwd", str(cwd)]
    if model:
        cmd += ["--model", model]
    return cmd + [f"@{prompt_file}"]


def rpc_command(model: str | None, cwd: Path, thinking: str | None = None) -> list[str]:
    """Interactive RPC command for one wake.

    Uses the same config overlay and system prompt as a normal one-shot wake: the
    room talks to Mishe's mind, with no speaker-specific persona setting. The
    dossier is sent as the first ``prompt`` frame rather than an ``@file`` argument
    (RPC mode rejects those). ``--no-session`` keeps the household's conversation
    out of ~/.omp and matches the one-shot engine's ephemeral run.
    """
    level = thinking if thinking in THINKING_LEVELS else DEFAULT_THINKING
    cmd = ["omp", "--config", str(overlay_file()), "--no-session", "--no-extensions",
           "--approval-mode", "yolo", "--mode", "rpc", "--no-ui",
           "--thinking", level, "--cwd", str(cwd)]
    if model:
        cmd += ["--model", model]
    return cmd


LOCAL_PROVIDERS = frozenset({"ollama"})
"""OMP providers served on this machine: they need no login and no API key. (nanbeige-local retired 2026-12-15: novice roles moved to nvidia/thinkingmachines/inkling-2-mini by owner request; magnitude-local/qwen4 retired 2026-12-15 with the Magnitude trial.)"""

_API_KEY_ENV = {
    "openrouter": "OPENROUTER_API_KEY",
    "opencode-go": "OPENCODE_API_KEY",
    "nvidia": "NVIDIA_API_KEY",
    "subq": "SUBQ_API_KEY",
    "sensenova": "SENSENOVA_API_KEY",
    "runcomputer": "RUNCOMPUTER_API_KEY",
    "tokenrouter": "TOKENROUTER_API_KEY",
    "kado": "KADO_API_KEY",
    "routerai": "ROUTERAI_API_KEY",
}


def credential_available(model: str, env: dict | None = None) -> bool:
    """Whether OMP has a local credential for this model's provider.

    Local providers need no login. Remote providers use an active credential
    metadata row or the provider's API-key environment variable, read from
    ``env`` when given (the environment the engine will actually run with)
    and from this process's environment otherwise. Credential values are
    never read, returned, refreshed or placed in evidence.
    """
    provider = model_provider(model)
    if provider in LOCAL_PROVIDERS:
        return True
    key_env = _API_KEY_ENV.get(provider)
    source = os.environ if env is None else env
    if key_env and source.get(key_env):
        return True
    directory = Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home() / ".omp" / "agent")
    try:
        credentials, _blocks = engine_boundary.credential_store(directory)
    except (OSError, ValueError):
        return False
    return any(row.get("provider") == provider and not row.get("disabled")
               for row in credentials.values())


def refused_before_effect(stream: Path) -> str | None:
    """The model error that ended a stream with no tool call (so nothing ran), else None.

    A retry starts a new provider attempt, so an error from a failed attempt cannot explain a
    later *silent* cut on its own. But when omp keeps retrying the same refusal, the newest error
    is the refusal that explains every attempt, and Mishe cuts inside omp's retry backoff (120 s
    first-output bound, 30 s backoff): clearing on each ``auto_retry_start`` left the cut with no
    cause at all, so the router never cooled the rate-limited candidate and the wake retried it
    every ~2 min (rtail novice on nvidia/qwen4-35b, 2026-12-16). Keep the newest error, but only
    while nothing after the last retry shows the provider answering: a provider event or tool
    call means the retry is live work, not the same refusal.
    """
    error = None
    answered_after_retry = False
    for event in stream_events(stream):
        kind = event.get("type")
        if kind == "auto_retry_start":
            answered_after_retry = False
            continue
        if kind == "message_update":
            inner = event.get("assistantMessageEvent")
            if isinstance(inner, dict) and inner.get("type") in PROVIDER_EVENT_TYPES:
                answered_after_retry = True
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        if any(isinstance(b, dict) and b.get("type") == "toolCall" for b in message.get("content") or []):
            return None
        if message.get("role") == "assistant" and message.get("stopReason") == "error":
            error = str(message.get("errorMessage") or "model error")[:300]
    if answered_after_retry:
        return None
    return error


def startup_timing(stream: Path, pid: int | None, spawned_at: float | None,
                   log_dir: Path | None = None) -> dict:
    """Seconds from spawn to omp's local-startup milestones (decoded in engine_boundary)."""
    return engine_boundary.omp_startup_timing(stream, pid, spawned_at, log_dir=log_dir)


def saw_provider_output(stream: Path) -> bool:
    """True once the stream holds a provider event: the model has actually begun answering.

    ``omp`` opens the assistant turn optimistically: it writes ``message_start`` with an empty
    ``content`` 40-110 ms after the user turn, before the provider has answered anything
    (measured across 14 wake streams; 2.5M events show ``message_update`` never precedes it).
    So the assistant ``message_start`` cannot tell a live provider from a stall: a stalled run
    writes the same optimistic marker and then goes quiet, which is exactly the case the
    first-output bound must catch.

    The provider's own first event is a ``message_update`` carrying an ``assistantMessageEvent``
    (``text_start``, ``thinking_start`` or ``toolcall_start``): that is the model producing
    output. Byte growth cannot stand in for it, because a stall writes the optimistic
    ``message_start`` and then nothing.
    ``omp`` retries a failed request inside the same stream, so an event from an earlier
    attempt is not evidence the current one is answering: only events after the newest
    ``auto_retry_start`` count (2026-12-10 05:30Z docs wake: the first attempt emitted its
    events, the retry stayed silent, and the 120 s bound did not fire).
    """
    seen = 0
    retry_at = 0
    with stream.open("rb") as handle:
        for line in handle:
            seen += len(line)
            if RETRY_START in line:
                retry_at = seen
    for event in stream_events(stream, offset=retry_at):
        if event.get("type") == "message_update":
            inner = event.get("assistantMessageEvent")
            if isinstance(inner, dict) and inner.get("type") in PROVIDER_EVENT_TYPES:
                return True
    return False


# Provider text for an account that cannot pay for another call (MiniMax 402 "Token Plan usage limit ... insufficient_balance";
# Qianfan 403 "Access denied due to overdue account" (param=account_overdue), a paywall the account clears only when paid;
# Sensenova 429 "token plan entitlement exhausted" (type=quota_exceeded_error), a spent plan behind a 429 that would
# otherwise read as an ordinary rate limit: tgft-wake@docs 2026-12-15 18:13Z reconciled eight docs wakes on it).
QUOTA_MARKERS = ("insufficient_balance", "usage limit has been reached", "usage limit", "status 402", "402 ",
                 "account_overdue", "overdue account", "entitlement exhausted")


def is_quota_error(error: str | None) -> bool:
    if not error:
        return False
    low = error.lower()
    return any(marker in low for marker in QUOTA_MARKERS)


# A provider that answers "429 Rate limit exceeded" is not out of quota: the same request may
# succeed minutes later. It is a refusal-class event (no tool call ran), so the router falls
# through at once, but the cool-off it leaves is short and role-scoped, not a window for the
# whole site (operator DM 299311).
RATE_LIMIT_MARKERS = ("429 rate limit", "rate limit", "rate_limit_error", "too many requests",
                      "status 429")


def is_rate_limit_error(error: str | None) -> bool:
    """True when the provider refused because of a rate limit rather than a quota exhaustion."""
    if not error:
        return False
    low = error.lower()
    return any(marker in low for marker in RATE_LIMIT_MARKERS)


def spent_quota_after_effect(stream: Path) -> str | None:
    """The quota error the provider returned to the run's own retry or assistant turn, else None.

    Only structured provider errors count (an auto-retry that ended in failure, an assistant error turn), never
    tool output: a tool result that quotes quota text is not the account running out. The effect may already have
    happened (tool calls ran), so the caller cools the account and does not fall through to another candidate.
    """
    error = None
    for event in stream_events(stream):
        if event.get("type") == "auto_retry_end" and event.get("success") is False:
            text = event.get("finalError")
        else:
            message = event.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant" or message.get("stopReason") != "error":
                continue
            text = message.get("errorMessage")
        if text and is_quota_error(str(text)):
            error = str(text)[:300]
    return error


def rate_limit_after_effect(stream: Path) -> str | None:
    """The provider's 429 that ended the run after it acted, else None.

    Same structured sources as ``spent_quota_after_effect`` (a failed auto-retry, an assistant
    error turn), never tool output. A 429 here is not the short refusal-class retry: the run
    already made tool calls, so it is not retried inside the wake, but the provider has said how
    long it will keep refusing and every role sharing the account would lose its next wake the
    same way. ``retry_after_ms`` carries that stated delay when the provider named one.
    """
    error = None
    for event in stream_events(stream):
        if event.get("type") == "auto_retry_end" and event.get("success") is False:
            text = event.get("finalError")
        else:
            message = event.get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant" or message.get("stopReason") != "error":
                continue
            text = message.get("errorMessage")
        if text and is_rate_limit_error(str(text)):
            error = str(text)[:300]
    return error


class OmpEngine:
    name = "omp"

    def __init__(self, model: str | None = None, env: dict | None = None, thinking: str | None = None,
                 interactive: bool = False):
        refuse_banned_model(model)
        self.model, self.extra_env, self.thinking = model, env or {}, thinking
        self.interactive = interactive
        self.stream: Path | None = None
        self.reset_at: float | None = None
        """Epoch seconds of the reset a quota error named (set with spent_quota), else None."""
        self.first_output_s: float | None = None
        """Seconds from engine start to the first provider event's detection (None if never seen)."""

    def preview(self, *, cwd) -> dict:
        """The engine, model and argv the next run would launch, built without starting it."""
        prompt = Path(cwd) / "PROMPT.md"
        argv = (rpc_command(self.model, Path(cwd), self.thinking) if self.interactive
                else command(self.model, Path(cwd), prompt, self.thinking))
        return {"engine": self.name, "model": self.model, "argv": argv}

    def spent_quota(self) -> str | None:
        """After a run: the quota error that ended it after acting, for the router to cool the account.

        Also records the reset the error names in ``reset_at``, so the router's cool-off ends
        at the provider's window instead of the flat account default.
        """
        error = spent_quota_after_effect(self.stream) if self.stream else None
        if error is not None:
            self.reset_at = reset_at({"result": error}, now=time.time())
        return error

    def rate_limited_after_effect(self) -> str | None:
        """After a run: the provider's 429 that ended it after acting, for the router to cool the account."""
        return rate_limit_after_effect(self.stream) if self.stream else None

    def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None) -> int:
        prompt_file = Path(prompt_file)
        stream = self.stream = prompt_file.with_suffix(".out.jsonl")
        started: dict = {}

        def _start(pid):
            started["pid"], started["wall"] = pid, time.time()
            if on_start is not None:
                on_start(pid)

        if self.interactive:
            from . import engine_omp_rpc
            home = env.get("MISHE_SEED_HOME")
            role = str(env.get("MISHE_ROLE") or "")
            wake_key = env.get("MISHE_WAKE_KEY")
            try:
                code = engine_omp_rpc.run_session(
                    rpc_command(self.model, Path(cwd), self.thinking), prompt_file=prompt_file,
                    stream=stream, env=dict(env, **self.extra_env), cwd=Path(cwd),
                    timeout=timeout, hard_timeout=hard_timeout, on_start=_start,
                    first_event=lambda: saw_provider_output(stream), first_output_s=FIRST_OUTPUT_S,
                    on_first_output=lambda s: setattr(self, "first_output_s", s),
                    home=Path(home) if home else None, role=role, wake_key=wake_key)
            except EngineTimeout as exc:
                if exc.cut == "first_output":
                    detail = dict(exc.detail or {})
                    detail.update(startup_timing(stream, started.get("pid"), started.get("wall")))
                    exc.detail = detail
                error = refused_before_effect(stream) if exc.cut == "first_output" else None
                if error is not None and is_rate_limit_error(error):
                    raise EngineRateLimited(f"provider rate limit before any tool call: {error}") from exc
                raise
            # An interactive RPC process exits 0 after its turn even when the model
            # refused; classify that refusal the same way the one-shot engine does.
            error = refused_before_effect(stream)
            if error is not None and is_quota_error(error):
                # The refusal names when the window reopens: record it before raising so the
                # router cools the account to the provider's reset, not the flat default.
                self.reset_at = reset_at({"result": error}, now=time.time())
                raise EngineExhausted(f"account out of quota before any tool call: {error}")
            if error is not None and is_rate_limit_error(error):
                raise EngineRateLimited(f"provider rate limit before any tool call: {error}")
            if error is not None:
                raise EngineRejected(f"model refused before any tool call: {error}")
            return code
        try:
            code = engine_process.run_bounded(
                command(self.model, Path(cwd), prompt_file, self.thinking), env=dict(env, **self.extra_env),
                cwd=Path(cwd), timeout=timeout, stdout_to=stream, on_start=_start, hard_timeout=hard_timeout,
                first_event=lambda: saw_provider_output(stream), first_output_s=FIRST_OUTPUT_S,
                on_first_output=lambda s: setattr(self, "first_output_s", s))
        except EngineTimeout as exc:
            if exc.cut == "first_output":
                detail = dict(exc.detail or {})
                detail.update(startup_timing(stream, started.get("pid"), started.get("wall")))
                exc.detail = detail
            error = refused_before_effect(stream) if exc.cut == "first_output" else None
            if error is not None and is_rate_limit_error(error):
                raise EngineRateLimited(f"provider rate limit before any tool call: {error}") from exc
            raise
        error = refused_before_effect(stream) if code != 0 else None
        if error is not None and is_quota_error(error):
            self.reset_at = reset_at({"result": error}, now=time.time())
            raise EngineExhausted(f"account out of quota before any tool call: {error}")
        if error is not None and is_rate_limit_error(error):
            raise EngineRateLimited(f"provider rate limit before any tool call: {error}")
        if error is not None:
            raise EngineRejected(f"model refused before any tool call: {error}")
        return code

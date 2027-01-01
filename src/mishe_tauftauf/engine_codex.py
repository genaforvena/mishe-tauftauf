"""Codex CLI as a one-shot engine: ``codex exec`` reading the dossier on stdin.

Mishe drives the ``codex`` CLI that already holds the ChatGPT login. It never copies
the OAuth tokens into an omp store: two clients sharing one rotating refresh token can
invalidate both (operator DM 15:20Z, 2026-11-15).

Built defensively: nothing enables it by itself, so it runs only where a site's
``engine/routes.json`` names ``codex`` (the live plant's does, on ``codex-a``). The operator
decided on 2026-11-18 that codex minds run without the codex sandbox (they commit, run
systemctl and tmux and push, as the claude and omp minds do); the host guard and the
protected limits are the boundary, not ``-s``.
"""
from __future__ import annotations

import time
from pathlib import Path

from . import claude_error_text, codex_text, engine_process
from .engine_omp import is_quota_error, is_rate_limit_error
from .model_policy import refuse_banned_model
from .engine_errors import EngineAuthDead, EngineExhausted, EngineRateLimited, EngineRejected

SANDBOX = "danger-full-access"
"""Sandbox passed as ``-s``: the operator's decision (2026-11-18); workspace-write was too narrow for minds."""

THINKING_LEVELS = ("minimal", "low", "medium", "high", "xhigh")
EFFECT_ITEM_TYPES = frozenset({"command_execution", "file_change", "mcp_tool_call", "web_search"})
"""Item kinds that mean the model acted (a tool or file effect happened), not just answered."""
FIRST_OUTPUT_S = 120.0
"""How long a wake waits for codex's first item event before the run is cut (operator DM 299288
window, same as omp's). ``thread.started``/``turn.started`` are written optimistically before the
provider answers (measured on live streams 2026-12-14), so only an ``item.*`` event counts."""
ERROR_EVENT_TYPES = frozenset({"error", "turn.failed"})

# The ChatGPT-account refusal for a model name the account cannot use (measured 2026-11-15).
UNSUPPORTED_MARKERS = ("is not supported when using codex with a chatgpt account", "model is not supported")

# Plain-text auth errors codex prints when it cannot authenticate are not JSONL
# events, so refused_before_effect sees none. Scanning raw output lets the router
# cool codex-a and fall through to the next candidate instead of killing the role.
# The decode lives in codex_text.raw_auth_error (external text boundary).
AUTH_MARKERS = ("not logged in", "codex login", "CODEX_API_KEY")


def command(model: str, cwd: Path, sandbox: str = SANDBOX, thinking: str | None = None) -> list[str]:
    # No --ephemeral: the rollout the CLI writes carries the account's rate_limits reading, the only
    # evidence codex_usage has. Without it codex-a stays UNREADABLE and the router never picks a codex route.
    from .codex_usage import codex_executable
    cmd = [codex_executable(), "exec", "--skip-git-repo-check", "-s", sandbox,
           "-m", model, "--json", "-C", str(cwd)]
    if sandbox == "workspace-write":
        # workspace-write makes /tmp and $TMPDIR writable roots and puts a protective '.git' placeholder
        # in each on the HOST while the wake runs. validate_home rejects a site with a '.git' in any ancestor,
        # so every pytest tmp site failed ("not an initialized site") and the delivery check went red
        # (3 deliveries, 234 failures, 2026-11-15). Keep /tmp and $TMPDIR out of the writable roots.
        cmd += ["-c", "sandbox_workspace_write.exclude_slash_tmp=true",
                "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true"]
    if thinking in THINKING_LEVELS:
        cmd += ["-c", f'model_reasoning_effort="{thinking}"']
    # The trailing "-" makes codex read the prompt from stdin. Without it the CLI waits on
    # "Reading additional input from stdin" forever.
    return cmd + ["-"]


def events(stream: Path):
    """Each parseable JSONL event of a codex stream; malformed lines are skipped, never trusted."""
    if not stream.is_file():
        return
    with stream.open(errors="replace") as fh:
        for line in fh:
            value = codex_text.json_line(line)
            if value is not None:
                yield value


def _error_text(event: dict) -> str | None:
    """The provider text of an error event, or None when the event is not an error."""
    if event.get("type") not in ERROR_EVENT_TYPES:
        return None
    error = event.get("error")
    if isinstance(error, dict):
        text = error.get("message")
    else:
        text = error if isinstance(error, str) else event.get("message")
    return str(text or event.get("type"))[:300]


def acted(stream: Path) -> bool:
    """True once codex ran a tool or changed a file: the effect may have happened."""
    for event in events(stream):
        item = event.get("item")
        if codex_text.is_item_event(event) and isinstance(item, dict) and item.get("type") in EFFECT_ITEM_TYPES:
            return True
    return False


def refused_before_effect(stream: Path) -> str | None:
    """The provider error that ended a stream with no tool or file effect, else None."""
    if acted(stream):
        return None
    error = None
    for event in events(stream):
        text = _error_text(event)
        if text is not None:
            error = text
    return error


def spent_quota_after_effect(stream: Path) -> str | None:
    """A quota error codex returned after it acted: the account is spent, the effect is unknown."""
    error = None
    for event in events(stream):
        text = _error_text(event)
        if text and is_quota_error(text):
            error = text
    return error



def saw_provider_output(stream: Path) -> bool:
    """True once the stream holds an item event: the model has actually begun producing work."""
    for event in events(stream):
        item = event.get("item")
        if codex_text.is_item_event(event) and isinstance(item, dict):
            return True
    return False
def is_unsupported_model(error: str | None) -> bool:
    if not error:
        return False
    low = error.lower()
    return any(marker in low for marker in UNSUPPORTED_MARKERS)


class CodexEngine:
    name = "codex"

    def __init__(self, model: str, env: dict | None = None, thinking: str | None = None, sandbox: str = SANDBOX):
        refuse_banned_model(model)
        self.model, self.extra_env, self.thinking, self.sandbox = model, env or {}, thinking, sandbox
        self.stream: Path | None = None
        self.reset_at: float | None = None
        """Epoch seconds of the reset a quota error named (set with spent_quota), else None."""
        self.first_output_s: float | None = None
        """Seconds from engine start to the first item event's detection (None if never seen)."""

    def preview(self, *, cwd) -> dict:
        """The engine, model and argv the next run would launch, built without starting it."""
        return {"engine": self.name, "model": self.model,
                "argv": command(self.model, Path(cwd), self.sandbox, self.thinking)}

    def spent_quota(self) -> str | None:
        """After a run: the quota error that ended it after acting, for the router to cool the account.

        Also records the reset the error names in ``reset_at``: the ChatGPT-account refusal says
        when its window reopens ("try again at Dec 24th, 2026 6:22 PM"), so the router's cool-off
        ends at the provider's window instead of the flat account default.
        """
        error = spent_quota_after_effect(self.stream) if self.stream else None
        if error is not None:
            self.reset_at = claude_error_text.reset_at({"result": error}, now=time.time())
        return error

    def run(self, prompt_file, *, env, cwd, timeout, on_start=None, hard_timeout=None) -> int:
        prompt_file = Path(prompt_file)
        stream = self.stream = prompt_file.with_suffix(".out.jsonl")
        code = engine_process.run_bounded(
            command(self.model, Path(cwd), self.sandbox, self.thinking), env=dict(env, **self.extra_env),
            cwd=Path(cwd), timeout=timeout, stdin_from=prompt_file, stdout_to=stream,
            on_start=on_start, hard_timeout=hard_timeout,
            first_event=lambda: saw_provider_output(stream), first_output_s=FIRST_OUTPUT_S,
            on_first_output=lambda s: setattr(self, "first_output_s", s))
        error = refused_before_effect(stream) if code != 0 else None
        # Only a failed run is a login refusal: a completed run may quote these markers in its
        # own assistant text or command output, and raising here would cool an account after effects.
        raw_auth = codex_text.raw_auth_error(stream, AUTH_MARKERS) if code != 0 else None
        if raw_auth is not None:
            raise EngineAuthDead(f"codex not authenticated before any tool call: {raw_auth}")
        if error is not None and is_quota_error(error):
            # The refusal still names the window that reopens: record it before raising so the
            # router cools the account to the provider's reset, not the flat default (same as spent_quota).
            self.reset_at = claude_error_text.reset_at({"result": error}, now=time.time())
            raise EngineExhausted(f"account out of quota before any tool call: {error}")
        if error is not None and is_rate_limit_error(error):
            raise EngineRateLimited(f"provider rate limit before any tool call: {error}")
        if error is not None:
            kind = "model not usable on this account" if is_unsupported_model(error) else "model refused"
            raise EngineRejected(f"{kind} before any tool call: {error}")
        return code

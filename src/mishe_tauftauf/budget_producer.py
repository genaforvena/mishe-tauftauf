"""Producer for the one-source budget file (docs/budget-json-contract.md, schema 1).

This producer writes the `accounts` section (account windows from the engine status
(quota.json shape) and the native Claude tap), the `routing` section (the router's own
assess() over those accounts), the `cooling` section (the router's own cooldown state), and the
ledger sections `free_models`, `paid_models`, `unclassified_models` (ledger candidates absent from
routes.json, UNKNOWN) and `per_mind` (outcome counts, pending selects and the last outcome from
routing-ledger.jsonl), plus a `ledger` meta block (events read, malformed rows skipped, newest event
time), and per fresh window `burn_h` (used fraction per hour) and `eta_s` (seconds to 100% at that burn) from the
rate histories. Candidate token counts are a later slice. Pure functions here; file IO is limited to the atomic writer and the history reads.

Fail-closed rules from the contract: a window is FRESH only when its own observation is
within MAX_AGE_S and its reset lies in the future; any window whose fields are not all
numeric is left out (never read as 0%); a missing or unreadable account is UNREADABLE.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
import time
from pathlib import Path

from mishe_tauftauf.claude_quota_text import CLAUDE_HISTORY
from mishe_tauftauf.quota_history_text import read_jsonl_rows, split_quota_label

SCHEMA = 1
MAX_AGE_S = 900.0
PRODUCER = "src/mishe_tauftauf/budget_producer.py"
WINDOW_TAP_KEYS = {"5h": "five_hour", "7d": "seven_day"}
SOURCE_STATES = ("FRESH", "STALE", "UNKNOWN", "UNATTRIBUTED", "UNREADABLE")
BURN_HISTORY_S = 6 * 3600.0   # history considered for burn; older points are dropped
BURN_MIN_SPAN_S = 1500.0      # a burn needs at least this much observed span
BURN_RESET_TOL_S = 120.0      # points from a previous window (different reset) are not the same window
WINDOW_DURATION_S = {"5h": 5 * 3600.0, "7d": 7 * 24 * 3600.0, "30d": 30 * 24 * 3600.0,
                     "1440m": 24 * 3600.0, "43200m": 30 * 24 * 3600.0}  # elapsed-window fallback and router pacing need the length; 30d was the engine's name for codex-a's free-plan monthly window, now labeled 1440m/43200m by the rollout reader
BURN_ELAPSED_MIN_H = 1.0      # the elapsed-window estimate needs this much elapsed window time (was 0.25: 2026-11-26 claude 5h read RED on 20 min of window, 10% used -> 30%/h -> ETA 2h57m against a 4h40m reset; the real trend was ~7%/h)
ENGINE_HISTORY = "quota-history.jsonl"         # rows: {at, q: {"acct/window": [remaining, reset]}}


def _num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def window_fresh_at(observed_at, reset_at, now) -> bool:
    """The one freshness rule: observed within MAX_AGE_S of `now` (not from the future) and reset still ahead.
    The router re-applies this at decision time, so a label written earlier cannot outlive its window."""
    return _num(observed_at) and _num(reset_at) and now - MAX_AGE_S <= observed_at <= now + 5 and reset_at > now


def _state(observed_at, reset_at, now, source_state="FRESH") -> str:
    if source_state != "FRESH":
        return source_state
    return "FRESH" if window_fresh_at(observed_at, reset_at, now) else "STALE"


def _window(used, reset_at, observed_at, source, now, source_state="FRESH") -> dict:
    return {
        "used": used,
        "remaining": 1 - used,
        "reset_at": reset_at,
        "source": source,
        "observed_at": observed_at,
        "state": _state(observed_at, reset_at, now, source_state),
    }


def native_claude_windows(tap, now, malformed: list | None = None) -> dict:
    """Claude windows from the native tap. used_percentage is 0..100; a window with any
    non-numeric field is omitted (a null resets_at once crashed the reader)."""
    windows = {}
    if not isinstance(tap, dict) or tap.get("source") != "claude-native-usage":
        return windows
    for window, key in WINDOW_TAP_KEYS.items():
        x = tap.get(key)
        if not isinstance(x, dict):
            continue
        used_pct, reset_at, observed_at = x.get("used_percentage"), x.get("resets_at"), x.get("observed_at")
        if not all(_num(v) for v in (used_pct, reset_at, observed_at)):
            if malformed is not None:
                malformed.append(window)
            continue
        windows[window] = _window(used_pct / 100, reset_at, observed_at, "claude-native-usage", now)
    return windows


def _source_state(value) -> str:
    """The engine's own state label, or UNKNOWN when it is absent or not a label the engine reports."""
    return value if value in SOURCE_STATES else "UNKNOWN"


def engine_windows(account_row, now, malformed: list | None = None) -> dict:
    """Windows from one engine status account row: {state, observed_at?, windows: {w: {remaining, reset_at, state?}}}.

    Provenance is the engine's own observation time: a window's `observed_at`, else the account's
    (the collector writes the engine's fetched_at there). A row with no observation time is dropped, never
    stamped with the collection time. A window is FRESH only when the engine labels it FRESH (and its
    account too); any other label, or a missing label, is carried as that non-FRESH state."""
    windows = {}
    if not isinstance(account_row, dict):
        return windows
    account_state = _source_state(account_row.get("state"))
    for window, v in (account_row.get("windows") or {}).items():
        if not isinstance(v, dict):
            if malformed is not None:
                malformed.append(window)
            continue
        remaining, reset_at = v.get("remaining"), v.get("reset_at")
        observed_at = v.get("observed_at", account_row.get("observed_at"))
        if not all(_num(x) for x in (remaining, reset_at, observed_at)):
            if malformed is not None:
                malformed.append(window)
            continue
        source = _source_state(v.get("state")) if account_state == "FRESH" else account_state
        windows[window] = _window(1 - remaining, reset_at, observed_at, "engine-usage", now, source)
    return windows


def recent_burn(points, reset_at) -> float | None:
    """Pure: burn per hour (used fraction) from (at, used, reset) points of one window.
    Only points whose reset matches this window count; the reading must span BURN_MIN_SPAN_S.
    Negative deltas (a reset inside the span) are not burn. None when there is no honest reading."""
    pts = sorted(
        (at, used) for at, used, reset in points
        if _num(at) and _num(used) and _num(reset) and abs(reset - reset_at) < BURN_RESET_TOL_S
    )
    if len(pts) < 2 or pts[-1][0] - pts[0][0] < BURN_MIN_SPAN_S:
        return None
    (t0, u0), (t1, u1) = pts[0], pts[-1]
    return max(u1 - u0, 0.0) / ((t1 - t0) / 3600.0)


def _history_rows(path: Path, now: float) -> list:
    """Rows of a JSONL history within BURN_HISTORY_S of now. Unreadable or undecodable lines are skipped."""
    return [
        row for row in read_jsonl_rows(path)
        if _num(row.get("at")) and now - BURN_HISTORY_S <= row["at"] <= now + 5
    ]


def load_burn_history(home: Path, now: float) -> dict:
    """{(account, window): [(at, used, reset), ...]} from native Claude and engine quota histories.
    The claude windows are keyed as ("claude", "5h"|"7d"); engine windows as (account, window)."""
    points: dict = {}
    budget_dir = home / "operator" / "budget"
    for row in _history_rows(budget_dir / CLAUDE_HISTORY, now):
        for window, key in WINDOW_TAP_KEYS.items():
            v = row.get(key)
            if isinstance(v, list) and len(v) == 2:
                points.setdefault(("claude", window), []).append((row["at"], _pct_used(v[0]), v[1]))
    for row in _history_rows(budget_dir / ENGINE_HISTORY, now):
        q = row.get("q")
        if not isinstance(q, dict):
            continue
        for label, v in q.items():
            account, window = split_quota_label(label)
            if account and isinstance(v, list) and len(v) == 2:
                points.setdefault((account, window), []).append((row["at"], _engine_used(v[0]), v[1]))
    return points


def _pct_used(x):
    return x / 100 if _num(x) else None


def _engine_used(remaining):
    return 1 - remaining if _num(remaining) else None


def elapsed_window_burn(used, reset_at, window: str, now: float) -> float | None:
    """Pure: burn per hour estimated from the elapsed part of a known-length window (used / hours elapsed).
    Used only when the rate history has no honest reading. None when the window length is unknown, nothing is
    used yet, or less than BURN_ELAPSED_MIN_H of the window has elapsed. This is an estimate, not a measurement:
    the caller tags it burn_source="window-elapsed"."""
    duration = WINDOW_DURATION_S.get(window)
    if duration is None or not all(_num(v) for v in (used, reset_at, now)) or used <= 0:
        return None
    elapsed_h = (duration - (reset_at - now)) / 3600.0
    if elapsed_h < BURN_ELAPSED_MIN_H:
        return None
    return used / elapsed_h


def _attach_burn(windows: dict, account: str, burn: dict | None, now: float) -> None:
    """Add burn_h, eta_s and burn_source to each FRESH window. Non-fresh windows get None: a stale reading is no burn.
    burn_source is "history" (rate history reading), "window-elapsed" (fallback estimate) or None (no burn)."""
    for window, w in windows.items():
        burned, source = None, None
        if w["state"] == "FRESH":
            if burn is not None:
                burned = recent_burn(burn.get((account, window), []), w["reset_at"])
                source = "history" if burned is not None else None
            if burned is None:
                burned = elapsed_window_burn(w["used"], w["reset_at"], window, now)
                source = "window-elapsed" if burned is not None else None
        w["burn_h"] = burned
        w["burn_source"] = source
        w["eta_s"] = (1 - w["used"]) / burned * 3600.0 if burned else None


def build_accounts(status: dict | None, tap, now: float, burn: dict | None = None) -> dict:
    """Accounts section. `status` is the engine status dict (or None if unreadable).
    `burn` is the history from load_burn_history; without it burn_h and eta_s are None."""
    accounts = {}
    engine = (status or {}).get("accounts") if isinstance(status, dict) else None
    for name, row in (engine or {}).items():
        if not isinstance(row, dict):
            continue
        bad: list = []
        windows = engine_windows(row, now, bad)
        accounts[name] = {"provider": row.get("provider"), "windows": windows}
        # Carry the source's own diagnosis (e.g. an OMP credential block with an until time) so a
        # reader of budget.json can tell a blocked account from an unmeasured one; without it every
        # consumer repeats bare "unreadable" and the question recurs (operator, 2026-12-12).
        reason = row.get("reason")
        if isinstance(reason, str) and reason:
            accounts[name]["reason"] = reason[:200]
        blocked_until = row.get("blocked_until")
        if isinstance(blocked_until, str) and blocked_until:
            accounts[name]["blocked_until"] = blocked_until[:64]
        if bad:
            accounts[name]["malformed"] = bad
    bad = []
    claude = native_claude_windows(tap, now, bad)
    accounts["claude"] = {"provider": "claude-code", "windows": claude}
    if bad:
        accounts["claude"]["malformed"] = bad
    # WHEN the source last spoke, not when this file was produced. The native tap rewrites its
    # reading every tick, so this stamp stays recent while the tap keeps running; a tap that stops
    # leaves a stale stamp, which is the only way a reader can tell "unreadable right now" from
    # "nothing has read this account for hours" (2026-12-02: the native /usage report lost its
    # window lines upstream and the account sat UNREADABLE 58 h with no age on the row).
    if isinstance(tap, dict) and _num(tap.get("observed_at")):
        accounts["claude"]["source_observed_at"] = tap["observed_at"]
    engine_rows = engine if isinstance(engine, dict) else {}
    for name in list(accounts):
        if name == "claude":
            continue
        row = engine_rows.get(name)
        if not isinstance(row, dict):
            continue
        if _num(row.get("observed_at")):
            accounts[name]["source_observed_at"] = row["observed_at"]
    reason = tap.get("error") if isinstance(tap, dict) else None
    if isinstance(reason, str) and reason:
        # Why the account is not fully measured: the tap's own diagnosis, named whenever the tap gives
        # one. It was once published only when no window mapped at all (2026-11-17: an idle five_hour
        # window made the account UNREADABLE with no cause, so every consumer could only repeat
        # "unreadable"). With per-window mapping the reason is what tells a reader WHICH window is
        # unproven while the others still read the account (2026-11-30).
        accounts["claude"]["reason"] = reason[:200]
    for name, row in accounts.items():
        _attach_burn(row["windows"], name, burn, now)
        states = {w["state"] for w in row["windows"].values()}
        row["state"] = "UNREADABLE" if not row["windows"] or row.get("malformed") else "FRESH" if states == {"FRESH"} else "STALE"
        # A source reason can name a condition the windows cannot show (an OMP credential
        # block with an until time, the native tap's unproven window): the remaining windows
        # may all be FRESH while the account is not fully usable and must not admit. Published
        # contract: docs/budget-json-contract.md, account state rules; budget-consistency
        # rejects FRESH with a reason (2026-12-20 go-a credential block).
        if row["state"] == "FRESH" and row.get("reason"):
            row["state"] = "STALE"
    # The native tap's own label still gates the account: an UNKNOWN sample keeps a published window's
    # own FRESH state, but the ACCOUNT is STALE, because one of its windows is unproven (2026-11-30: an
    # idle five_hour window reported no reset, and a FRESH account label would have told every consumer
    # the claude budget was fully measured when its session window was not).
    if accounts["claude"]["windows"] and tap.get("state") not in (None, "FRESH") and isinstance(tap, dict):
        accounts["claude"]["state"] = "STALE"
    return accounts


def build_budget(status: dict | None, tap, now: float, burn: dict | None = None) -> dict:
    return {
        "schema": SCHEMA,
        "produced_at": now,
        "producer": PRODUCER,
        "accounts": build_accounts(status, tap, now, burn),
        "unknowns": [] if status is not None else ["engine status unavailable"],
    }


def legacy_engine_key(home: Path, role: str) -> str | None:
    """Candidate-style key for a declared role that runs on its legacy ``engines/ROLE.json``.

    A role absent from ``routes.json`` runs directly on its configured engine (or the default
    Claude engine when it has no config), not through the router.  The budget window still
    names the model the next wake launches, so read the same engine selection the wake uses;
    unreadable or unbanned model configs return None and stay UNKNOWN, never a guessed model.
    """
    from . import engines
    try:
        engine = engines.for_role(home, role)
    except (OSError, TypeError, ValueError):
        return None
    name, model = getattr(engine, "name", None), getattr(engine, "model", None)
    if not isinstance(name, str) or not name or not isinstance(model, str) or not model:
        return None
    return f"{name}:{model}:-"


def _add_legacy_roles(home: Path, routing: dict) -> dict:
    """Add declared roles absent from routes.json to the routing view's role rows.

    The router never selects these roles; their row carries decision ``legacy`` and a single
    eligible trail entry naming the configured engine, so the budget window can show every
    declared mind's next model while the router's state and routed roles stay unchanged.
    """
    from .roles import declared
    try:
        declared_roles = declared(home)
    except OSError:
        return routing
    roles = dict(routing.get("roles") or {})
    for role in sorted(declared_roles - set(roles)):
        key = legacy_engine_key(home, role)
        if key is None:
            roles[role] = {"selected": None, "decision": "legacy-unknown", "trail": []}
        else:
            roles[role] = {"selected": key, "decision": "legacy",
                           "trail": [{"key": key, "verdict": "eligible", "selected": True,
                                      "reason": "configured legacy engine (role is not in routes.json)"}]}
    routing = dict(routing)
    routing["roles"] = roles
    return routing


def build_routing(home: Path, payload: dict, now: float) -> dict:
    """The `routing` section: the router's own assess() over this payload's accounts and the
    router's cooling and running state, so the view cannot disagree with the next selection.
    Declared roles absent from routes.json are added as decision ``legacy`` rows naming their
    configured engine, so the budget window lists every mind, not only routed ones."""
    from . import engine_router as er

    try:
        routes = er.load_routes(home)
        state = er._load_state(home)
    except ValueError as exc:
        return {"state": "RED", "reason": f"routes file invalid: {exc}", "roles": {}, "cooled": []}
    except OSError as exc:
        return {"state": "UNKNOWN", "reason": f"routes or routing state unreadable: {exc}", "roles": {}, "cooled": []}
    running = None
    if routes is not None:
        running = er.running_candidates(home, now_ms=now * 1000,
                                        horizon_s=routes.get("hard_timeout_s", er.DEFAULT_HARD_TIMEOUT_S))
    tally = er.measured_tally(home, now_ms=now * 1000)
    result = er.assess(routes, er.status_from_payload(payload, now), state["cooling"], now * 1000,
                       running=running, tally=tally)
    return _add_legacy_roles(home, result)


def build_cooling(home: Path, now: float) -> dict:
    """The `cooling` section: the router's own cooling entries (routing state, keyed as the router
    keys them), so the view reads the same cooldowns the next selection will honour. An entry
    whose `until` is not a finite number is dropped, never read as cooled-forever or never-cooled."""
    from . import engine_router as er

    try:
        cooling = er._load_state(home)["cooling"]
    except (OSError, ValueError):
        return {}
    out = {}
    for key, until in cooling.items():
        if not _num(until):
            continue
        out[key] = {"until": until, "active": until > now * 1000}
    return out


LEDGER_WINDOWS = (("1h", 3600.0), ("24h", 86400.0))
TOKEN_NOTE = ("per-candidate out/in tokens unattributed: state.json buckets are keyed provider|model, "
              "not router candidate; null until attributed")


def _ledger_tally(events, now: float, *, horizon_s: float | None = None) -> dict:
    """Pure: outcome counts per (role, candidate key) for each window, the latest outcome, the
    pending selects (a select with no closing outcome or fallback for the same wake, role and key,
    and still countable as running when ``horizon_s`` is given), and the newest ledger timestamp
    in epoch ms (the read watermark, not the producer clock).

    Every outcome counts, timeouts and no-yield included, because that is where burn is highest.
    Only `outcome` rows count as turns; a `fallback` closes a select without counting a turn.
    An outcome whose timestamp cannot be read is not counted and is returned as `unreadable`.
    A select, outcome or fallback row without a role or key string cannot be attributed to any candidate;
    it is not counted and is returned as `malformed` (partial evidence, never folded into another slot).

    With ``horizon_s`` a select the router no longer counts as running is not pending either: an
    interrupted wake writes no outcome, so without expiry 105 selects stayed open on 2026-12-13,
    100 of them older than a day, and the published `pending` read as load that did not exist.
    The rule is ``running_candidates``': the select's stamped ceiling, or the site horizon when
    it carries none, plus ``RUNNING_SETTLE_GRACE_S``.
    """
    state = _empty_ledger_state()
    _ledger_apply(state, events)
    return _ledger_view(state, now, horizon_s)


LEDGER_STATE_VERSION = 1
LEDGER_STATE = "engine/budget-ledger-state.json"
LEDGER_OUTCOME_RETAIN_S = 48 * 3600.0
"""Outcome rows kept in the scan state: the 24 h count window plus a day of slack for a
backward producer clock step, so a move back within a day cannot drop countable rows."""


def _empty_ledger_state() -> dict:
    return {"offset": 0, "line_number": 0, "events": 0, "skipped_count": 0,
            "first_skipped_line": None, "watermark": None, "malformed": 0, "unreadable": 0,
            "last": {}, "outcomes": [], "opens": {}, "dev": None, "ino": None,
            "head_sha256": "", "tail_sha256": ""}


def _ceiling_s(value):
    """The select's ceiling when it is a finite number, else None (JSON-safe for the state)."""
    return value if _num(value) and value > 0 else None


def _ledger_apply(state: dict, events) -> None:
    """Fold decoded ledger events into the running scan state (see :func:`_ledger_view`).

    Same row rules as the windows :func:`_ledger_tally` used to apply in one pass: an
    outcome updates the slot's all-time last outcome and joins the retained outcome rows;
    a select/fallback/outcome updates the open-select count per (wake, role, key); rows
    without a role or key string count as malformed, outcome rows whose timestamp cannot
    be read count as unreadable, and the watermark is the newest readable timestamp of
    any row.
    """
    from .router_text import iso_ms

    for ev in events:
        at = iso_ms(ev.get("at"))
        if at is not None and (state["watermark"] is None or at > state["watermark"]):
            state["watermark"] = at
        role, key, wake = ev.get("role"), ev.get("key"), ev.get("wake")
        kind = ev.get("event")
        if kind not in ("select", "outcome", "fallback"):
            continue
        if not isinstance(role, str) or not isinstance(key, str):
            state["malformed"] += 1
            continue
        ident = (wake, role, key)
        if kind == "select":
            count = state["opens"].get(ident, (0, None, None))[0]
            state["opens"][ident] = (count + 1, at, _ceiling_s(ev.get("ceiling_s")))
            continue
        opened = state["opens"].get(ident)
        if opened is not None:
            if opened[0] > 1:
                state["opens"][ident] = (opened[0] - 1, opened[1], opened[2])
            else:
                del state["opens"][ident]
        if kind == "fallback":
            continue
        if at is None:
            state["unreadable"] += 1
            continue
        slot = (role, key)
        previous = state["last"].get(slot)
        if previous is None or at >= previous[0]:
            state["last"][slot] = (at, {"outcome": ev.get("outcome"), "at": ev.get("at")}, role)
        state["outcomes"].append((at, role, key))


def _ledger_view(state: dict, now: float, horizon_s: float | None = None) -> dict:
    """The tally view (:func:`_ledger_tally`'s shape) for ``now`` and the route ``horizon_s``."""
    from .engine_router import RUNNING_SETTLE_GRACE_S

    now_ms = now * 1000
    counts = {slot: {name: 0 for name, _ in LEDGER_WINDOWS} for slot in state["last"]}
    for at, role, key in state["outcomes"]:
        slot = (role, key)
        window = counts.get(slot)
        if window is None:
            window = counts[slot] = {name: 0 for name, _ in LEDGER_WINDOWS}
        for name, span in LEDGER_WINDOWS:
            if now_ms - span * 1000 <= at <= now_ms + 5000:
                window[name] += 1
    pending: dict = {}
    for ident, (n, at, ceiling_s) in state["opens"].items():
        if n <= 0:
            continue
        if horizon_s is not None:
            if at is None:
                continue
            horizon = ceiling_s if ceiling_s is not None else horizon_s
            if now_ms - at > (horizon + RUNNING_SETTLE_GRACE_S) * 1000:
                continue
        role, key = ident[1], ident[2]
        pending[(role, key)] = pending.get((role, key), 0) + n
    return {"counts": counts, "last": state["last"], "pending": pending,
            "watermark": state["watermark"], "unreadable": state["unreadable"],
            "malformed": state["malformed"]}


def _ledger_prune(state: dict, now: float, horizon_s: float | None) -> None:
    """Drop outcome rows and open selects that can no longer change any view.

    An outcome older than the retention floor is outside the 24 h window; an open select
    whose route horizon plus grace has passed is no longer pending and its wake is over,
    so no later row can revive it. The ledger only appends, so pruning is monotone.
    """
    from .engine_router import RUNNING_SETTLE_GRACE_S

    now_ms = now * 1000
    keep_from = now_ms - LEDGER_OUTCOME_RETAIN_S * 1000
    state["outcomes"] = [row for row in state["outcomes"] if row[0] >= keep_from]
    expired = []
    for ident, (n, at, ceiling_s) in state["opens"].items():
        if n <= 0 or at is None:
            expired.append(ident)
            continue
        if horizon_s is not None:
            horizon = ceiling_s if ceiling_s is not None else horizon_s
            if now_ms - at > (horizon + RUNNING_SETTLE_GRACE_S) * 1000:
                expired.append(ident)
    for ident in expired:
        del state["opens"][ident]


def _encode_ledger_state(state: dict) -> dict:
    return {
        "version": LEDGER_STATE_VERSION, "dev": state["dev"], "ino": state["ino"],
        "offset": state["offset"], "line_number": state["line_number"],
        "head_sha256": state["head_sha256"], "tail_sha256": state["tail_sha256"],
        "events": state["events"], "skipped_count": state["skipped_count"],
        "first_skipped_line": state["first_skipped_line"], "watermark": state["watermark"],
        "malformed": state["malformed"], "unreadable": state["unreadable"],
        "last": [[role, key, at, payload["outcome"], payload["at"]]
                 for (role, key), (at, payload, _role) in state["last"].items()],
        "outcomes": [[at, role, key] for at, role, key in state["outcomes"]],
        "opens": [[wake, role, key, n, at, ceiling_s]
                  for (wake, role, key), (n, at, ceiling_s) in state["opens"].items()],
    }


def _int_field(data: dict, name: str, *, minimum: int = 0) -> int | None:
    value = data.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= minimum else None


def _decode_ledger_state(data, path: Path, stat) -> dict | None:
    """The saved scan state when it validates and still describes the ledger prefix at its offset.

    None (full rescan) when the cache is missing, corrupt, another version, from another
    file (dev/ino), longer than the file, or when the bytes before its offset changed
    (fingerprint mismatch): the cached aggregates are evidence only for that prefix.
    """
    from .router_text import ledger_fingerprint

    if not isinstance(data, dict) or data.get("version") != LEDGER_STATE_VERSION:
        return None
    dev, ino = data.get("dev"), data.get("ino")
    if not isinstance(dev, int) or isinstance(dev, bool) or not isinstance(ino, int) or isinstance(ino, bool):
        return None
    if dev != stat.st_dev or ino != stat.st_ino:
        return None
    offset = _int_field(data, "offset")
    line_number = _int_field(data, "line_number")
    events = _int_field(data, "events")
    skipped_count = _int_field(data, "skipped_count")
    malformed = _int_field(data, "malformed")
    unreadable = _int_field(data, "unreadable")
    first_skipped = data.get("first_skipped_line")
    watermark = data.get("watermark")
    head, tail = data.get("head_sha256"), data.get("tail_sha256")
    if offset is None or line_number is None or events is None or skipped_count is None \
            or malformed is None or unreadable is None:
        return None
    if not (first_skipped is None or (isinstance(first_skipped, int) and not isinstance(first_skipped, bool)
                                      and first_skipped >= 1)):
        return None
    if not (watermark is None or _num(watermark)):
        return None
    if not isinstance(head, str) or not isinstance(tail, str):
        return None
    if offset > stat.st_size:
        return None
    if ledger_fingerprint(path, offset) != (head, tail):
        return None

    state = _empty_ledger_state()
    state.update({"offset": offset, "line_number": line_number, "events": events,
                  "skipped_count": skipped_count, "first_skipped_line": first_skipped,
                  "watermark": watermark, "malformed": malformed, "unreadable": unreadable,
                  "dev": dev, "ino": ino, "head_sha256": head, "tail_sha256": tail})
    rows = data.get("last")
    outcomes = data.get("outcomes")
    opens = data.get("opens")
    if not isinstance(rows, list) or not isinstance(outcomes, list) or not isinstance(opens, list):
        return None
    for entry in rows:
        if not (isinstance(entry, list) and len(entry) == 5):
            return None
        role, key, at, outcome, at_text = entry
        if not isinstance(role, str) or not isinstance(key, str) or not _num(at) or not isinstance(at_text, str):
            return None
        state["last"][(role, key)] = (at, {"outcome": outcome, "at": at_text}, role)
    for entry in outcomes:
        if not (isinstance(entry, list) and len(entry) == 3):
            return None
        at, role, key = entry
        if not _num(at) or not isinstance(role, str) or not isinstance(key, str) or (role, key) not in state["last"]:
            return None
        state["outcomes"].append((at, role, key))
    for entry in opens:
        if not (isinstance(entry, list) and len(entry) == 6):
            return None
        wake, role, key, n, at, ceiling_s = entry
        if not isinstance(role, str) or not isinstance(key, str) or not isinstance(n, int) \
                or isinstance(n, bool) or n <= 0 or not (at is None or _num(at)):
            return None
        if ceiling_s is not None and not isinstance(ceiling_s, (int, float)):
            return None
        if isinstance(wake, (list, dict)):
            return None
        try:
            ident = (wake, role, key)
            hash(ident)
        except TypeError:
            return None
        state["opens"][ident] = (n, at, _ceiling_s(ceiling_s))
    return state


def _ledger_row(tally: dict, slot, meta: dict, present: bool, watermark_ms) -> dict:
    """One model or per-role row. Counts are null when the ledger is missing (UNKNOWN, never 0)."""
    counts = tally["counts"].get(slot, {name: 0 for name, _ in LEDGER_WINDOWS})
    last = tally["last"].get(slot)
    row = dict(meta)
    for name, _ in LEDGER_WINDOWS:
        row[f"turns_{name}"] = counts[name] if present else None
        row[f"out_{name}"] = None
        row[f"in_{name}"] = None
    row["last_outcome"] = last[1] if last and present else None
    row["pending"] = tally["pending"].get(slot, 0) if present else None
    row["observed_at"] = watermark_ms / 1000 if present and watermark_ms is not None else None
    return row


def build_ledger(home: Path, now: float) -> dict:
    """The ledger sections (`free_models`, `paid_models`, `per_mind`) from routing-ledger.jsonl and the
    routes file. Free candidates (`free: true`, no account) never sum into a paid account; a candidate
    absent from the routes is kept with `in_routes: false`, not dropped. Token fields are null until
    candidate-level attribution exists (see TOKEN_NOTE)."""
    from . import engine_router as er
    from .router_text import ledger_fingerprint, ledger_scan

    unknowns: list = []
    try:
        routes = er.load_routes(home)
    except (OSError, ValueError) as exc:
        routes = None
        unknowns.append(f"routes unreadable, free/paid split unknown: {exc}")
    path = er._dir(home) / er.LEDGER
    present = path.exists()
    if not present:
        unknowns.append("routing ledger missing: ledger sections are UNKNOWN")
    horizon = (routes or {}).get("hard_timeout_s", er.DEFAULT_HARD_TIMEOUT_S)
    state = None
    if present:
        # The ledger is append-only and grows (~19 MB, 48k rows by 2026-12-24); decoding all of it
        # every 10 minutes re-reads it for counts that only need the last 24 h, while last_outcome
        # and the malformed counts cover the whole file. Keep the whole-file aggregates in a scan
        # state beside the ledger and read only the bytes appended since its offset; a missing or
        # mismatched state (new file, truncated or rewritten ledger, corrupt cache) rescans from 0.
        stat = path.stat()
        cache_path = home / LEDGER_STATE
        state = _decode_ledger_state(_read_json(cache_path), path, stat)
        if state is None:
            state = _empty_ledger_state()
        events, skipped_lines, end, line_number = ledger_scan(path, state["offset"], state["line_number"])
        state["events"] += len(events)
        if skipped_lines:
            state["skipped_count"] += len(skipped_lines)
            if state["first_skipped_line"] is None:
                state["first_skipped_line"] = skipped_lines[0]
        _ledger_apply(state, events)
        _ledger_prune(state, now, horizon)
        state["offset"], state["line_number"] = end, line_number
        state["dev"], state["ino"] = stat.st_dev, stat.st_ino
        fingerprint = ledger_fingerprint(path, end)
        if fingerprint is None:
            unknowns.append("routing ledger changed while it was being scanned; scan cache not updated")
        else:
            state["head_sha256"], state["tail_sha256"] = fingerprint
            try:
                write_atomic(cache_path, _encode_ledger_state(state))
            except OSError as exc:
                unknowns.append(f"ledger scan cache {cache_path.name} not written: {exc}; next run rescans the ledger")
        tally = _ledger_view(state, now, horizon)
    else:
        tally = _ledger_view(_empty_ledger_state(), now, horizon)
    if state is not None and state["skipped_count"]:
        unknowns.append(f"{state['skipped_count']} ledger row(s) not a JSON object skipped "
                        f"(first at line {state['first_skipped_line']}); counts exclude them")
    if tally["unreadable"]:
        unknowns.append(f"{tally['unreadable']} ledger outcome row(s) with unreadable timestamps not counted")
    if tally["malformed"]:
        unknowns.append(f"{tally['malformed']} ledger row(s) with no role or key not attributed; counts exclude them")
    if present:
        unknowns.append(TOKEN_NOTE)

    meta: dict = {}
    roles: dict = {}
    if routes is not None:
        for role, cands in (routes.get("roles") or {}).items():
            for c in cands:
                key = er.candidate_key(c)
                account = c.get("account")
                meta[key] = {"free": bool(c.get("free")), "account": account, "in_routes": True}
                roles.setdefault(role, set()).add(key)
    retired_keys = {er.candidate_key(c) for c in (routes or {}).get("retired", [])}
    unrouted: set = set()
    for (role, key) in list(tally["counts"]) + list(tally["pending"]):
        if key not in meta and key not in retired_keys:
            unrouted.add(key)
        roles.setdefault(role, set()).add(key)
    if unrouted:
        # Not in routes.json: free or paid cannot be read from the file, so neither classified section
        # claims it. Its totals and last outcome go to `unclassified_models` (UNKNOWN, in_routes false),
        # and its per-role rows stay in per_mind; the unknown names it.
        unknowns.append("ledger candidates absent from routes, not classified: " + ", ".join(sorted(unrouted)))

    wm = tally["watermark"]
    free_models, paid_models, unclassified_models = {}, {}, {}
    for key, m in sorted(meta.items()):
        if m["free"]:
            base = {"free": True, "account": None, "in_routes": True, "verdict": "FREE",
                    "note": "no limit known"}
            # A free route has no account window to age. Its freshness is the producer's observation of the
            # roster, not the newest ledger event of any role: on a quiet ledger that event goes stale and
            # would hold a free route with an open slot (replay: 3900 s quiet, row FREE, wake skipped).
            free_models[key] = _model_row(tally, key, base, present, now * 1000)
        else:
            base = {"free": False, "account": m["account"], "in_routes": True, "verdict": None}
            if m["account"] is None:
                base["note"] = "subscription safety net: no account window is read"
            paid_models[key] = _model_row(tally, key, base, present, wm)
    for key in sorted(unrouted):
        base = {"free": None, "account": None, "in_routes": False, "verdict": "UNKNOWN",
                "note": "absent from routes.json: free or paid is not readable from the file"}
        unclassified_models[key] = _model_row(tally, key, base, present, wm)

    retired_models: dict = {}
    for key in sorted(retired_keys):
        base = {"free": None, "account": None, "in_routes": False, "verdict": "RETIRED",
                "note": "retired from routes.json: no role selects it"}
        retired_models[key] = _model_row(tally, key, base, present, wm)

    per_mind: dict = {}
    for role, keys in sorted(roles.items()):
        per_mind[role] = {}
        for key in sorted(keys):
            per_mind[role][key] = _ledger_row(tally, (role, key), {}, present, wm)
    # `newest_event_at` is the newest ledger event, not proof the collector ran or the ledger is complete:
    # an idle host and a failed writer both look like an old newest event. `produced_at` is the producer clock.
    ledger = {"present": present, "events": state["events"] if state is not None else 0,
              "malformed_skipped": (state["skipped_count"] + tally["malformed"]) if state is not None else 0,
              "newest_event_at": wm / 1000 if present and wm is not None else None,
              "produced_at": now}
    return {"free_models": free_models, "paid_models": paid_models, "unclassified_models": unclassified_models,
            "retired_models": retired_models, "per_mind": per_mind, "ledger": ledger, "ledger_unknowns": unknowns}


def _model_row(tally: dict, key: str, base: dict, present: bool, wm) -> dict:
    """A candidate's row across all roles: counts, pending and last outcome summed/latest over roles."""
    row = dict(base)
    slots = [s for s in set(tally["counts"]) | set(tally["pending"]) | set(tally["last"]) if s[1] == key]
    for name, _ in LEDGER_WINDOWS:
        total = sum(tally["counts"][s][name] for s in slots if s in tally["counts"]) if present else None
        row[f"turns_{name}"] = total
        row[f"out_{name}"] = None
        row[f"in_{name}"] = None
    row["pending"] = sum(tally["pending"].get(s, 0) for s in slots) if present else None
    latest = max((tally["last"][s] for s in slots if s in tally["last"]), default=None, key=lambda v: v[0])
    row["last_outcome"] = ({"role": latest[2], "outcome": latest[1]["outcome"], "at": latest[1]["at"]}
                           if latest and present else None)
    row["observed_at"] = wm / 1000 if present and wm is not None else None
    return row


def write_atomic(path: Path, payload: dict) -> None:
    """Write JSON to a temp file in the same directory, then replace; no partial reads."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(payload, handle, sort_keys=True, indent=1, allow_nan=False)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: Path):
    """Approved read (state_files.read_json); missing or unreadable input is None, never a guess."""
    from .state_files import read_json

    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


ROUTERAI_KEY_FILE = Path.home() / ".mesh" / "routerai.key"
ROUTERAI_CREDITS_URL = "https://routerai.ru/api/v1/credits"
ROUTERAI_TURN_WINDOW_S = 24 * 3600.0


def fetch_routerai_credits(timeout: float = 10.0) -> float:
    """The balance RouterAI exposes for the key (GET /api/v1/credits). Raises on any failure;
    the caller records UNKNOWN with the exception class only, never the key or a default."""
    from .decision_provider import fetch
    from .engine_boundary import decode_routerai_credits

    return decode_routerai_credits(fetch(ROUTERAI_CREDITS_URL, ROUTERAI_KEY_FILE, timeout))


def routerai_turns_24h(home: Path, now: float) -> int:
    """Outcome events for omp:routerai/* candidates in the last 24 h (routing-ledger.jsonl).

    Reads only the ledger tail that can hold a row stamped at or after the window
    (``router_text.ledger_events(since_ms=...)``) instead of decoding the whole
    append-only ledger on every 10-minute producer run; an unreadable ledger
    yields 0 turns, the contract read_jsonl_rows had."""
    from .engine_boundary import routerai_outcome_epoch
    from .router_text import ledger_events

    turns = 0
    since_ms = (now - ROUTERAI_TURN_WINDOW_S) * 1000.0
    try:
        for row in ledger_events(home / "engine" / "routing-ledger.jsonl", since_ms=since_ms):
            at = routerai_outcome_epoch(row)
            if at is not None and 0 <= now - at <= ROUTERAI_TURN_WINDOW_S:
                turns += 1
    except OSError:
        return 0
    return turns


def build_routerai(home: Path, now: float, fetch=fetch_routerai_credits) -> dict:
    """The two RouterAI budget lines. Both draw on one key balance, so both show it; the
    balance unit is RouterAI's `credits`, not confirmed as rubles. A failed read is UNKNOWN."""
    try:
        balance, failure = fetch(), None
    except Exception as exc:  # any failure is UNKNOWN; the reason carries no key material
        balance, failure = None, type(exc).__name__
    shared = {
        "provider": "routerai",
        "balance": balance,
        "balance_unit": "credits (RouterAI /api/v1/credits; not confirmed as rubles)",
        "balance_source": "routerai GET /api/v1/credits",
        "observed_at": now if balance is not None else None,
        "state": "FRESH" if balance is not None else "UNKNOWN",
        "reason": None if balance is not None else f"balance unreadable: {failure}",
    }
    # RouterAI exposes no per-call cost for the shared key, so spent is UNKNOWN.
    llm = dict(shared, kind="text-to-text LLM (minds' engines)",
               turns_24h=routerai_turns_24h(home, now),
               spend_limit=ROUTERAI_LLM_SPEND_LIMIT,
               spend_limit_unit="no cap: the key balance is the limit",
               spent=None, spend_remaining=None, spend_state="UNKNOWN",
               spend_reason="RouterAI exposes no per-call cost for the shared key balance",
               spend_source="turns counted from engine/routing-ledger.jsonl; RouterAI exposes no per-call cost")
    return {"llm": llm, "decision": decision_line(home, now, shared)}


ROUTERAI_LLM_SPEND_LIMIT = None  # owner 2026-12-31: Mishe may spend the whole RouterAI balance
ROUTERAI_BALANCE_HISTORY = "engine/routerai-balance.jsonl"


def _last_account_history_at(path: Path, account: str, now: float) -> float | None:
    """Latest usable observation for this account in the shared burn history."""
    observations = []
    for row in _history_rows(path, now):
        samples = row.get("q")
        if not isinstance(samples, dict):
            continue
        if any(
            split_quota_label(label)[0] == account
            and isinstance(sample, list) and len(sample) == 2 and all(_num(v) for v in sample)
            for label, sample in samples.items()
        ):
            observations.append(row["at"])
    return max(observations, default=None)


def append_codex_history(home: Path, now: float, codex: dict | None) -> None:
    """One quota-history row per codex-a observation, so codex burn is measured (recent_burn) instead of
    projected from the window average (elapsed fallback). Nothing else writes codex-a rows: without this
    a flat 7d reading (81% used for hours) still reported a 10h44m runs-out ETA. Only a FRESH reading is
    written; a stale or absent one writes nothing, so its gap stays UNKNOWN, not zero.
    The row is stamped with the engine's observation time (the windows' observed_at), never the producer
    clock. Compare that time with the last Codex observation because the shared file also has
    collector rows for other accounts, stamped with their collection time."""
    if not codex or codex.get("state") != "FRESH":
        return
    alias = codex_alias()
    q = {}
    observed = []
    for window, w in (codex.get("windows") or {}).items():
        if isinstance(w, dict) and _num(w.get("remaining")) and _num(w.get("reset_at")):
            q[f"{alias}/{window}"] = [w["remaining"], w["reset_at"]]
            if _num(w.get("observed_at")):
                observed.append(w["observed_at"])
    if not q or not observed:
        return
    at = max(observed)
    path = home / "operator" / "budget" / ENGINE_HISTORY
    last = _last_account_history_at(path, alias, now)
    if last is not None and at <= last:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": at, "q": q}, sort_keys=True) + "\n")


def codex_alias() -> str:
    from . import codex_usage
    return codex_usage.CODEX_ALIAS


def append_routerai_balance(home: Path, now: float, balance) -> None:
    """One row per successful balance read, so burn (the drop per hour) is measurable by
    checks/routerai-burn.py. A failed read (balance None) writes nothing: a gap is UNKNOWN, not zero."""
    if balance is None:
        return
    path = home / ROUTERAI_BALANCE_HISTORY
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"epoch": now, "balance": balance}, sort_keys=True) + "\n")

DECISION_CONFIG = "engine/decision-providers.json"
DECISION_PROVIDER = "routerai"


def decision_line(home: Path, now: float, shared: dict) -> dict:
    """The decision-model budget line (System One choice questions), separate from the LLM line.
    Calls and the daily cap come from the decision provider's own ledger; price per 1M input tokens is
    not read here, so it is null. Missing or unreadable config or ledger is UNKNOWN, never a default cap."""
    import datetime as _dt
    from . import decision_provider as dp

    kind = "System One decision models (choice questions; not LLMs)"
    base = dict(shared, kind=kind, model=None, daily_cap=None, calls_today=None, calls_remaining=None,
                spend_limit=None, spent=None, spend_remaining=None,
                price_per_1m_input=None, price_source="config price_per_token (RouterAI /models, 2026-11-14)")
    config = home / DECISION_CONFIG
    if not config.exists():
        return dict(base, observed_at=None, state="UNKNOWN",
                    reason=f"no decision_provider config at {DECISION_CONFIG}")
    try:
        provider = dp.select(dp.load_providers(config), DECISION_PROVIDER)
    except Exception as exc:  # the config reason carries no key material; the class name is enough here
        return dict(base, observed_at=None, state="UNKNOWN",
                    reason=f"decision config unreadable: {type(exc).__name__}")
    day = _dt.datetime.fromtimestamp(now, _dt.timezone.utc).date().isoformat()
    try:
        calls = dp.calls_today(provider, day)
        spent = dp.spent_total(provider, day)
    except ValueError as exc:
        return dict(base, model=provider.model, daily_cap=provider.daily_cap, spend_limit=provider.spend_limit,
                    price_per_1m_input=provider.price_per_token * 1e6, observed_at=None, state="UNKNOWN",
                    reason=f"decision ledger unreadable: {type(exc).__name__}")
    return dict(base, model=provider.model, daily_cap=provider.daily_cap, calls_today=calls,
                calls_remaining=max(provider.daily_cap - calls, 0), spend_limit=provider.spend_limit,
                spent=round(spent, 6), spend_remaining=round(max(provider.spend_limit - spent, 0.0), 6),
                price_per_1m_input=provider.price_per_token * 1e6,
                observed_at=now,
                state="FRESH", reason=None,
                balance_note="shared RouterAI key balance; /credits exposes no split per budget")


def main(home: Path, out: Path | None = None) -> int:
    """Produce the accounts section from the site home. Dry-run (stdout) unless `out` is given.
    The argv entrypoint is `mishe budget-produce` in runtime_cli, which owns argument parsing."""

    now = time.time()
    status = _read_json(home / "operator" / "budget" / "quota.json")
    tap = _read_json(home / "operator" / "budget" / "claude-native-quota.json")
    # codex-a windows come from the codex CLI's own rollouts (read-only, no credential); they replace
    # the omp status row, which is UNREADABLE while its stored login is dead.
    from . import codex_usage
    probed = codex_usage.refresh(now, home=home)
    # A probe takes seconds and the CLI stamps its own rollout later than the `now` above; advance the
    # one observation clock so the payload re-check (engine_windows -> window_fresh_at) does not read a
    # just-collected reading as future-dated and flip codex-a to STALE for this tick.
    if probed:
        now = max(now, time.time())
    codex = codex_usage.account_row(now)
    # A STALE rollout row (the codex CLI is logged out) must not hide a live FRESH reading from the engine's own
    # codex-a credential (omp store): 2027-01-01 the engine read codex-a FRESH at 14:39Z while the rollout row said STALE.
    # quota.json may parse to any JSON shape (a list, a string): only a dict is read, never dereferenced blindly.
    status_map: dict = status if isinstance(status, dict) else {}
    accounts_raw = status_map.get("accounts")
    accounts_map: dict = accounts_raw if isinstance(accounts_raw, dict) else {}
    engine_codex = accounts_map.get(codex_usage.CODEX_ALIAS)
    if codex is not None and codex.get("state") != "FRESH" and isinstance(engine_codex, dict) and engine_codex.get("state") == "FRESH":
        codex = None
    if codex is not None:
        status = dict(status_map, accounts=dict(accounts_map, **{codex_usage.CODEX_ALIAS: codex}))
    append_codex_history(home, now, codex)
    payload = build_budget(status, tap, now, load_burn_history(home, now))
    # RouterAI must be built before routing: build_routing() reads the whole payload through
    # status_from_payload(), which takes the RouterAI balance from payload["routerai"]["llm"].
    # Building it afterwards made the view's trail (and the observed engine-routing signal) say
    # "routerai balance unreadable" even while the live router read a funded/overdrawn balance.
    payload["routerai"] = build_routerai(home, now)
    append_routerai_balance(home, now, payload["routerai"]["llm"]["balance"])
    payload["routing"] = build_routing(home, payload, now)
    payload["cooling"] = build_cooling(home, now)
    ledger = build_ledger(home, now)
    payload["free_models"] = ledger["free_models"]
    payload["paid_models"] = ledger["paid_models"]
    payload["unclassified_models"] = ledger["unclassified_models"]
    payload["retired_models"] = ledger["retired_models"]
    payload["per_mind"] = ledger["per_mind"]
    payload["ledger"] = ledger["ledger"]
    payload["unknowns"] = payload["unknowns"] + ledger["ledger_unknowns"]
    if out:
        write_atomic(Path(out), payload)
        # The router stamps engine-routing only at wake outcomes (select, timeout, no
        # candidate); quiet windows let that 15-min signal expire even though the routing
        # inputs stay healthy. This producer runs every 10 min and already assessed
        # routing above, so re-observe that assessment here. Observe (not a bare
        # freshness beat) re-checks the value, so a silently broken routes file cannot
        # keep an old GREEN alive. Stamp at the actual write clock, not the pre-probe
        # `now`, so a wake outcome observed in between is never overwritten by an older time.
        from . import engine_router as er
        from . import signal_store
        er.observe(home, payload["routing"], now=time.time())
        # An UNKNOWN assessment (a stale provider window) leaves .seen untouched by design, so
        # this run's cadence beat is recorded separately: coverage then reads the reason, not a
        # "producer missed cadence" stale RED for a producer that ran on time.
        signal_store.beat(home, er.SIGNAL)
    else:
        print(json.dumps(payload, sort_keys=True, indent=1, allow_nan=False))
    return 0

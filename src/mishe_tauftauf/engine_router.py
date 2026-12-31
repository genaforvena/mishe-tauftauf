"""Inner engine router: per-role ordered candidates chosen from live account windows.

Site file ``engine/routes.json`` (one file, the only place candidates live)::

    {"version": 1, "cool_off_s": 1800, "env": {"PATH": "..."},
     "roles": {"health": [{"engine": "omp", "model": "opencode-go/beam-free", "account": "go-a"},
                          {"engine": "claude", "model": "claude-haiku-5-5", "account": null}]}}

A candidate is ``engine`` (``claude``, ``omp``, ``codex`` or ``qwen``), ``model`` and
``account`` (a registry alias, or null for a login with no window reading in this
router: the Claude subscription safety net and account-less qwen). A candidate may
also carry ``max_parallel``: the number of wakes that may use it at once. The router
counts the candidate's running wakes from the routing ledger and skips a candidate
that is at its cap, so the extra wake takes the next candidate instead of hitting
the provider's rate limit (operator DM 299311).

Choice is the first candidate in order that is not cooling off and is admitted
by :mod:`engine_policy` on the account windows in ``engine/budget.json`` (the
budget producer's one-source file; :func:`live_status` reads it). Admission needs
a FRESH account; UNKNOWN, STALE and UNREADABLE accounts are never evidence of
capacity and are skipped. A candidate with no account (a free model, the Claude
safety net or qwen) reads no window, so a missing file does not stop it.

Outcomes are judged from the wake's own yield receipt, not from the engine exit
code alone. A candidate that does not start falls through to the next one within
the same wake (no effect happened). A candidate whose wake times out, exits
without a yield, or leaves no receipt cools off for ``cool_off_s``. The first
timeout is role-scoped, except a silent stall (no live child before the deadline)
or a first-output cut (no output at the first-output bound), which cool the
candidate globally on first occurrence. A first-output cut whose own startup
timing shows local startup used at least half of that bound is not cooled: the
provider never got half the budget, so the cut is not evidence of provider
silence, and its ledger row records ``local_startup: true`` with ``scope: none``. An exit without a yield
also cools the candidate globally, and a repeat of either doubles the wait (up
to four base windows). A yield clears the role's rate-limit backoff but not the no-yield
cut count: a candidate that yields most wakes and still burns whole slots every hour is
not recovered, so its cuts count as repeats until they age out of CUT_HISTORY_S. A no-yield cut count is
kept while the cool-off it bought is running or a cut inside ``CUT_HISTORY_S``
is recorded, so a cut after only its cool-off expired is still a repeat inside
that window and starts over once the six hours pass. A rate-limit count is kept
only while its own window runs and starts over when that window expires.
A provider rate limit (HTTP 429) before any tool call is refusal-class: the wake
falls through at once and the candidate cools off
for that role only, for ``rate_limit_cool_off_s`` (doubling on repeats within one
window; a count whose window expired starts over, unlike a no-yield cut count kept
for ``CUT_HISTORY_S``), because
a rate limit is a transient provider condition and not a quota window. The one
exception is a free route (``account`` null, ``free`` true): every role on this
host draws on the same provider credential, so the provider cannot attribute the
refusal to one role, and the cool-off is written for the candidate itself (every
role) instead. Measured 2026-12-21: nvidia/thinkingmachines/inkling-2-mini, the
last candidate on 13 roles, answered 429 to 114/114 attempts in 24 h (no yield
from 12:00Z to 21:50Z), and the role-scoped cooling let every role run its own
engine spawn and fail again while the same key was refusing the others. A 429 that arrives after the
wake already acted is not retried inside the wake, but when the provider states a retry-after the
account is cooled for it (capped at ``max_retry_after_cool_off_s``) instead of the ordinary no-yield
wait, which is shorter than the provider's refusal. A refusal whose own text says the CLI
login can no longer authenticate (``EngineAuthDead``, e.g. Claude's "this login reached its
time limit and cannot be renewed") is not a per-model refusal: the candidate is blocked
host-wide for ``AUTH_DEAD_COOL_OFF_S`` (one hour), so each due wake does not re-select the
dead login and ``engine-routing`` reports RED while only that candidate remains. Every
selection, fallback and outcome is appended to ``engine/routing-ledger.jsonl``.
The ``engine-routing`` signal is GREEN when every role has a working candidate
and all account evidence is FRESH, UNKNOWN when evidence is stale or missing, and
RED when some role has no working candidate. An account that is UNREADABLE
(registered, but its provider publishes no usage window, e.g. subq-a) is not
missing evidence: it is a known, permanently windowless account whose route
simply holds, so it is named in ``unmeasured`` and never turns the aggregate
UNKNOWN. A STALE account carrying a structured ``blocked_until`` that parses to a
future time is also known unavailability (an OMP credential block with a stated end):
it is named in ``blocked`` and never turns the aggregate UNKNOWN. A past, malformed
or absent ``blocked_until`` falls through to STALE -> UNKNOWN. Any other STALE or
absent reading still does.
"""

import fcntl
import hashlib
import json
import math
import os
import signal
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import engine_policy as policy
from .router_text import ROUTE_TORN_READ_RETRY_S, file_lines, is_daily_free_cap, iso_ms, ledger_events, ledger_tail_events, load_json, model_provider, retry_after_ms, split_cooling_key
from . import owed, signal_store
from . import yielding
from .model_policy import refuse_banned_model
from .roles import INTERACTIVE as INTERACTIVE_ROLES
from .engine_omp import FIRST_OUTPUT_S, credential_available
from .engine_errors import (EngineAuthDead, EngineExhausted, EngineNotStarted, EngineRateLimited, EngineRejected,
                            EngineTimeout, EngineUnavailable)

ROUTES = "routes.json"
STATE = "routing-state.json"
LEDGER = "routing-ledger.jsonl"
SIGNAL = "engine-routing"
SIGNAL_MAX_AGE = 900.0
SIGNAL_REOFFER_S = 3600.0
TALLY_WINDOW_S = 604800.0   # a week: long enough to rank a rarely-tried candidate, short enough to forget an old burst
FAILURE_HALF_LIFE_S = 86400.0   # a day: an older failure halves its weight per day, matching the 1-day vs 7-day replay
HARD_CAP_REASON = "hard cap"   # literal in the EngineTimeout message of a cut at the engine ceiling
DEFAULT_COOL_OFF_S = 1800
AUTH_DEAD_COOL_OFF_S = 3600.0
"""Bounded block for a candidate whose CLI login cannot authenticate (EngineAuthDead).

Measured 2026-12-25 19:36-20:23Z: the Claude login hit its time limit ("Failed to authenticate:
this login reached its time limit and cannot be renewed") and 139 wakes selected it as the
safety net, failed before any tool call, and ended api_error with no yield. The safety net is
never cooled by an ordinary refusal, so the same dead login was re-selected every 2-5 min and
engine-routing stayed GREEN because it only judged candidate windows. A login only heals when
a human renews it, so the candidate is blocked host-wide for one hour: one cheap probe per
hour recovers it within an hour of renewal, instead of burning every due wake.
"""
DEFAULT_ACCOUNT_COOL_OFF_S = 5400  # a quota-exhausted account is out for a window, not a role retry
MAX_QUOTA_COOL_OFF_S = 86400     # ceiling of a provider-stated quota reset, one day
DEFAULT_HARD_TIMEOUT_S = 3600     # total runtime a wake may reach when it is still producing output
DEFAULT_RATE_LIMIT_COOL_OFF_S = 300   # a rate limit waits minutes, not the site-wide window
RATE_LIMIT_JITTER_FLOOR = 0.5   # a jittered wait keeps at least half the doubling backoff
MAX_RETRY_AFTER_COOL_OFF_S = 28800   # cap for a provider-stated retry-after, 8 h
MAX_RATE_LIMIT_COOL_OFF_S = 1800    # ceiling of the self-computed doubling backoff, the site-wide window
SHARED_RATE_LIMIT_HISTORY_S = 6 * 3600
"""How long a shared free route's refusal counts toward the next refusal's backoff.

Measured 2026-12-21 12:00Z..2026-12-22 07:30Z on the routing ledger: 108 marker-less 429
refusals of the shared free route nvidia/thinkingmachines/inkling-2-mini across 14 roles,
every cool_off_s in [151, 300] s (none escalated), median gap 2 min. The cooling entry was
shared by every role after a3a143a58, but the repeat count was keyed per role and expired
with the jittered wait it bought, so each newly due role read past=0 and paid a fresh first
refusal. A shared free route's refusals now count under the candidate key for the same six
hours as a cut, so successive refusals across roles double the backoff up to the 30 min
ceiling; a success clears it (see _clear), and an outage that ends is forgotten after 6 h.
"""
CUT_HISTORY_S = 6 * 3600
"""How long a no-yield cut counts toward a candidate's repeat count.

Measured 2026-12-19 from the routing ledger: 209 first-cut rows (scope=role, repeats=1) whose
same candidate had been cut within 6 h, binned by spacing -- 11 under 30 min, 32 at 30-60 min,
64 at 1-3 h, 102 at 3-6 h. The count used to expire with the 30 min window it bought, so a
candidate cut every 40-130 min never escalated and every new role paid its own first cut:
qwen4-35b-a3b health 16:18Z, pub 17:01Z, senses 18:18Z, witness 18:54Z (four 2100 s slots);
sensenova-6.9-flash 08:00-18:44Z on 18 Dec (eight cuts, ~12 engine-hours). Six hours holds
both, while an occasional single cut that ages out is forgotten; a yield does not erase the
count (2026-12-20: inkling-2-mini's interleaved yields reset it and every role paid a cut).
"""
SAME_OUTAGE_S = 120
"""Cuts of one candidate within this window are one provider incident, not repeats.

Concurrent wakes hit by one provider stall each cut the same candidate seconds apart and each
incremented the shared repeat counter (2026-12-22 16:29:02-05Z: pub, health and field-review
all cut tokenrouter with "no first output within 120s"; 21:11:43Z senses and 21:13:04Z
steward both "silent 600s before the 1800s deadline"). Replaying the ledger's cut rows with a
120 s cluster window: 37 of 85 7200 s cool-offs would have paid a lower tier, so one incident
no longer buys the 2 h cap by itself. The window is fixed from the incident's first cut and
not refreshed by later duplicates, which remain distinct incidents once outside it.
"""
ENGINES = ("claude", "omp", "codex", "qwen")
STALE_STATES = ("STALE", "UNKNOWN", "UNATTRIBUTED", "UNREADABLE")
UNREADABLE_STATE = "UNREADABLE"  # registered, but the provider publishes no usage window: known, not missing


def _dir(home) -> Path:
    return Path(home) / "engine"


def _iso(ms) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def candidate_key(c: dict) -> str:
    return f"{c['engine']}:{c['model']}:{c['account'] or '-'}"


def _free_provider(c: dict) -> str:
    """The provider a free route draws its daily allowance from: the model's prefix (``opencode-go/x`` -> ``opencode-go``)."""
    return model_provider(c["model"])


def role_key(role: str, key: str) -> str:
    """Cool-off key for a (role, candidate) pair: a timeout belongs to the role's task, not the model."""
    return f"{role}|{key}"


def _jittered_ms(off: float, wake: str | None) -> float:
    """Spread one cool-off inside ``[off * floor, off]`` by a hash of the wake.

    The same wake always gets the same wait, so a retry is reproducible; two wakes
    leaving one shared cool-off get different waits, so they do not retry together.
    Without a wake key the wait is unjittered: nothing identifies the retry.
    """
    if not wake or off <= 0:
        return off
    digest = hashlib.sha256(wake.encode("utf-8")).digest()
    share = int.from_bytes(digest[:8], "big") / 2 ** 64
    floor = off * RATE_LIMIT_JITTER_FLOOR
    return floor + (off - floor) * share


def cooling_table(cooling: dict, now_ms: float, cool_off_s: float = DEFAULT_COOL_OFF_S) -> list:
    """Active cool-offs: scope 'all' (provider evidence) or the role (timeouts), with age and time left."""
    rows = []
    for k, until in sorted(cooling.items()):
        if not isinstance(until, (int, float)) or until <= now_ms:
            continue
        role, cand = split_cooling_key(k)
        rows.append({"role": role or "all", "candidate": cand, "until": _iso(until),
                     "age_s": max(0, round(now_ms / 1000 - (until / 1000 - cool_off_s))),
                     "left_s": round((until - now_ms) / 1000)})
    return rows


def _is_safety_net(c: dict) -> bool:
    return c["engine"] == "claude" and c["account"] is None


def _no_window(c: dict) -> bool:
    """A candidate whose login has no account window in the router: Claude's safety net and qwen."""
    return c["account"] is None and c["engine"] in ("claude", "qwen")


def load_routes(home) -> dict | None:
    """The validated route table, or None when the site has no routes file."""
    path = _dir(home) / ROUTES
    if not path.is_file():
        return None
    value = load_json(path, retry_s=ROUTE_TORN_READ_RETRY_S)
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("roles"), dict):
        raise ValueError("invalid engine routes file")
    roles = {}
    for role, cands in value["roles"].items():
        if not isinstance(role, str) or not isinstance(cands, list) or not cands:
            raise ValueError(f"invalid engine routes for {role!r}")
        clean = []
        for c in cands:
            if not isinstance(c, dict) or c.get("engine") not in ENGINES or not isinstance(c.get("model"), str):
                raise ValueError(f"invalid engine candidate for {role!r}: {c!r}")
            account = c.get("account")
            if account is not None and not isinstance(account, str):
                raise ValueError(f"invalid account for {role!r}: {c!r}")
            free, thinking = c.get("free", False), c.get("thinking")
            if not isinstance(free, bool) or (free and (c["engine"] != "omp" or account is not None)):
                raise ValueError(f"'free' needs an omp candidate with no account for {role!r}: {c!r}")
            if thinking is not None and not isinstance(thinking, str):
                raise ValueError(f"invalid thinking for {role!r}: {c!r}")
            tmo = c.get("timeout_s")
            if tmo is not None and (isinstance(tmo, bool) or not isinstance(tmo, (int, float)) or tmo <= 0):
                raise ValueError(f"invalid timeout_s for {role!r}: {c!r}")
            hard = c.get("hard_timeout_s")
            if hard is not None and (isinstance(hard, bool) or not isinstance(hard, (int, float)) or hard <= 0):
                raise ValueError(f"invalid hard_timeout_s for {role!r}: {c!r}")
            cap = c.get("max_parallel")
            if cap is not None and (isinstance(cap, bool) or not isinstance(cap, int) or cap < 1):
                raise ValueError(f"invalid max_parallel for {role!r}: {c!r}")
            reserve = c.get("reserve_pct")
            if reserve is not None and (isinstance(reserve, bool) or not isinstance(reserve, (int, float))
                                        or not 0 <= reserve < 1):
                raise ValueError(f"invalid reserve_pct for {role!r}: {c!r}")
            pace = c.get("pace")
            if pace is not None and not isinstance(pace, bool):
                raise ValueError(f"invalid pace for {role!r}: {c!r}")
            entry = {"engine": c["engine"], "model": c["model"], "account": account}
            if reserve is not None:
                entry["reserve_pct"] = float(reserve)
            if pace:
                entry["pace"] = True
            if tmo is not None:
                entry["timeout_s"] = tmo
            if hard is not None:
                entry["hard_timeout_s"] = hard
            if cap is not None:
                entry["max_parallel"] = cap
            if free:
                entry["free"] = True
            if thinking is not None:
                entry["thinking"] = thinking
            tier = c.get("tier")
            if tier is not None:
                if isinstance(tier, bool) or not isinstance(tier, int) or tier < 0:
                    raise ValueError(f"invalid tier for {role!r}: {c!r}")
                entry["tier"] = tier
            clean.append(entry)
        roles[role] = clean
    env = value.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise ValueError("invalid engine routes env")
    cool = value.get("cool_off_s", DEFAULT_COOL_OFF_S)
    if isinstance(cool, bool) or not isinstance(cool, (int, float)) or cool < 0:
        raise ValueError("invalid cool_off_s")
    account_cool = value.get("account_cool_off_s", DEFAULT_ACCOUNT_COOL_OFF_S)
    if isinstance(account_cool, bool) or not isinstance(account_cool, (int, float)) or account_cool < 0:
        raise ValueError("invalid account_cool_off_s")
    hard = value.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S)
    if isinstance(hard, bool) or not isinstance(hard, (int, float)) or hard <= 0:
        raise ValueError("invalid hard_timeout_s")
    rate_cool = value.get("rate_limit_cool_off_s", DEFAULT_RATE_LIMIT_COOL_OFF_S)
    if isinstance(rate_cool, bool) or not isinstance(rate_cool, (int, float)) or rate_cool < 0:
        raise ValueError("invalid rate_limit_cool_off_s")
    max_rate_cool = value.get("max_rate_limit_cool_off_s", MAX_RATE_LIMIT_COOL_OFF_S)
    if isinstance(max_rate_cool, bool) or not isinstance(max_rate_cool, (int, float)) or max_rate_cool < rate_cool:
        raise ValueError("invalid max_rate_limit_cool_off_s")
    # Candidates removed from every role (Ilya DM 300461). The budget reports them as
    # retired, not unclassified; no role may select them.
    retired = []
    for c in value.get("retired", []):
        if not isinstance(c, dict) or c.get("engine") not in ENGINES or not isinstance(c.get("model"), str):
            raise ValueError("invalid retired candidate in engine routes")
        retired.append({"engine": c["engine"], "model": c["model"], "account": c.get("account")})
    return {"roles": roles, "cool_off_s": cool, "account_cool_off_s": account_cool, "env": env,
            "hard_timeout_s": hard, "rate_limit_cool_off_s": rate_cool,
            "max_rate_limit_cool_off_s": max_rate_cool, "retired": retired}


def retired_keys(routes: dict | None) -> frozenset:
    """The candidate keys named in the routes ``retired`` list: no role may select them."""
    if not routes:
        return frozenset()
    return frozenset(candidate_key(c) for c in routes.get("retired", []))


def _row_key(row: dict) -> str:
    key = row.get("key")
    return key if isinstance(key, str) else ""


def _row_at(row: dict) -> float:
    at = row.get("at")
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else 0.0


def _load_state(home, now_ms: float | None = None) -> dict:
    """Read the routing state; with ``now_ms``, a repeat count outside ``CUT_HISTORY_S`` reads as zero.

    The repeat count measures a candidate failing again inside ``CUT_HISTORY_S``, not a lifetime
    total: a cool-off that simply expires never cleared it, so one bad burst put a candidate at
    the 2 h cap on its next single cut (2026-12-15 03:31 and 04:31Z, 57 and 107 min with no
    dispatch while both free routes were held out). ``cut_history`` records when each cut
    happened, so a candidate cut every 40 min escalates while one that failed once and then
    stayed clean is unaffected once the window passes. A yield does not clear the history: the
    2026-12-20 ledger shows inkling-2-mini yielding between hard-cap cuts, which reset the count
    to zero on every cycle. ``timeout_expiry`` still records the end
    of the cool-off each count bought, so ``cooling_reset`` reads it as before; the count no
    longer expires with it (measured 2026-12-19: 209 first-cut rows within 6 h of the same
    candidate's previous cut, because the 30 min window expired before the next role tried).

    ``rate_limit_at`` records when each rate-limit count was last written, so a success can
    clear only the counts older than the wake that succeeded (see ``_clear``).

    ``self_cooling`` marks the cooling entries the router computed for itself (a timeout or
    refusal doubling, a rate-limit backoff, a plain rejection cool-off). ``cooling_reset`` must
    not wait for one of those: it is an ordinary retry, and a provider-stated reset is written
    only by ``_cool(stated=True)``. Before the marker existed the distinction was inferred by
    comparing values, which failed whenever ``timeout_expiry`` was absent: a success clears
    ``timeout_expiry`` for every start time but keeps a newer cooling entry (``_clear``), so a
    role timeout survived as an entry with nothing left to compare it to and parked the wake on
    its own 30 min doubling (review finding on release 9fabe6b75f0e, 2026-12-18).
    """
    path = _dir(home) / STATE
    if not path.is_file():
        return {"cooling": {}, "cooled_at": {}, "self_cooling": {}, "rate_limits": {},
                "rate_limit_expiry": {}, "rate_limit_at": {}, "timeouts": {},
                "timeout_expiry": {}, "cut_history": []}
    value = load_json(path)
    cooling = value.get("cooling") if isinstance(value, dict) else None
    cooled_at = value.get("cooled_at") if isinstance(value, dict) else None
    # None (not {}) when the record has no marker: ``cooling_reset`` reads a record
    # written before the marker by the old rule instead of trusting an absent mark.
    self_cooling = value.get("self_cooling") if isinstance(value, dict) else None
    self_cooling = self_cooling if isinstance(self_cooling, dict) else None
    rate_limits = value.get("rate_limits") if isinstance(value, dict) else None
    rate_expiry = value.get("rate_limit_expiry") if isinstance(value, dict) else None
    timeouts = value.get("timeouts") if isinstance(value, dict) else None
    expiry = value.get("timeout_expiry") if isinstance(value, dict) else None
    history = value.get("cut_history") if isinstance(value, dict) else None
    timeouts = timeouts if isinstance(timeouts, dict) else {}
    expiry = expiry if isinstance(expiry, dict) else {}
    history = [row for row in history if isinstance(row, dict)] if isinstance(history, list) else []
    rate_limits = rate_limits if isinstance(rate_limits, dict) else {}
    rate_expiry = rate_expiry if isinstance(rate_expiry, dict) else {}
    rate_at = value.get("rate_limit_at") if isinstance(value, dict) else None
    rate_at = rate_at if isinstance(rate_at, dict) else {}
    if now_ms is not None:
        cutoff = now_ms - CUT_HISTORY_S * 1000
        history = [row for row in history if _row_at(row) > cutoff]
        # A count is kept while it is in the history or while the cool-off it bought is still
        # running: a record written before ``cut_history`` existed has no rows, and dropping its
        # count on the first unrelated save (a rate-limit write, a yield) would forget repeats the
        # old expiry rule still holds. The union changes nothing for a record with history -- its
        # cool-off (at most 2 h) always ends inside ``CUT_HISTORY_S`` -- and a cut writes a row.
        timeouts = {key: count for key, count in timeouts.items()
                    if now_ms <= expiry.get(key, 0) or any(_row_key(row) == key for row in history)}
        expiry = {key: until for key, until in expiry.items() if key in timeouts}
        rate_limits = {key: count for key, count in rate_limits.items() if now_ms <= rate_expiry.get(key, 0)}
        rate_expiry = {key: until for key, until in rate_expiry.items() if key in rate_limits}
    state = {"cooling": cooling if isinstance(cooling, dict) else {},
             "cooled_at": cooled_at if isinstance(cooled_at, dict) else {},
             "self_cooling": self_cooling,
             "rate_limits": rate_limits,
             "rate_limit_expiry": rate_expiry,
             "rate_limit_at": rate_at,
             "timeouts": timeouts,
             "timeout_expiry": expiry,
             "cut_history": history}
    if now_ms is not None:
        state["rate_limit_at"] = {key: at for key, at in rate_at.items() if key in rate_limits}
    return state


def _marks(state: dict) -> dict:
    """The ``self_cooling`` marks of a loaded state, created on the first write.

    A record that never had the marker loads with ``self_cooling`` None (``cooling_reset``
    reads it by the old rule); the first write gives it an empty mark table.
    """
    if state.get("self_cooling") is None:
        state["self_cooling"] = {}
    return state["self_cooling"]


def _raise_cooling(state: dict, key: str, until_ms: float, at_ms: float, *, stated: bool) -> float:
    """Keep the later of the active and new cooling windows for ``key``; return the persisted end.

    A later refusal with a shorter jittered wait must not shorten a longer window already
    recorded for the same candidate (2026-12-22: docs cooled inkling-2-mini for 1779 s,
    field-review's refusal 6 s later overwrote it with 924 s, and discover and docs
    selected inside the first window at 18:07:30Z once the shorter one expired).
    """
    current = state["cooling"].get(key)
    prev_at = state["cooled_at"].get(key)
    if isinstance(prev_at, (int, float)) and not isinstance(prev_at, bool) and prev_at > at_ms:
        at_ms = prev_at
    if isinstance(current, (int, float)) and not isinstance(current, bool) and current >= until_ms:
        # Still record when this key was last reported cooling: a success must have started
        # after every cooling row, including a shorter one that did not extend the window.
        state["cooled_at"][key] = at_ms
        return current
    state["cooling"][key] = until_ms
    state["cooled_at"][key] = at_ms
    if stated:
        _marks(state).pop(key, None)
    else:
        _marks(state)[key] = True
    return until_ms


def _save_state(home, state: dict) -> None:
    directory = _dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / (STATE + ".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(tmp, directory / STATE)


@contextmanager
def _state_lock(home):
    """Serialize routing state read-modify-write operations across wakes."""
    directory = _dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".routing-state.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def record(home, event: dict, *, now_ms: float) -> None:
    """Append one routing event to the ledger (append-only, one JSON object per line)."""
    directory = _dir(home)
    directory.mkdir(parents=True, exist_ok=True)
    line = dict(event, at=_iso(now_ms))
    with open(directory / LEDGER, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, sort_keys=True) + "\n")


@contextmanager
def _outcome_on_sigterm(home, attempt: dict, *, kill=os.kill):
    """Record an outcome row when the wake is SIGTERMed while this attempt is open.

    systemd stops a wake unit with SIGTERM at its TimeoutStartSec or at host shutdown,
    and the process dies before the normal outcome write: the ledger keeps only the
    select and detectors have to reconstruct the kill from the unit journal (2026-12-23
    pub spent 76 min queued, then died at 17:38:20Z by TimeoutStartSec). Write one
    ``terminated`` outcome while an attempt is open, then restore the default action so
    systemd still sees the stop. ``terminated`` closes the select without penalising the
    candidate in ``outcome_tally``: the stop is host scheduling, not the model's failure.
    """
    if threading.current_thread() is not threading.main_thread():
        # signal.signal is main-thread only; an off-main call (tests, in-process
        # workers) keeps the existing stop semantics rather than raising.
        yield
        return

    def _on_sigterm(signum, _frame):
        try:
            record(home, {**attempt, "event": "outcome", "outcome": "terminated",
                          "reason": f"SIGTERM {signum} before outcome (unit stopped)"},
                   now_ms=time.time() * 1000)
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            kill(os.getpid(), signal.SIGTERM)

    previous = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        yield
    finally:
        if signal.getsignal(signal.SIGTERM) is _on_sigterm:
            signal.signal(signal.SIGTERM, previous)


RUNNING_SETTLE_GRACE_S = 120.0
"""Settling slack past a select's own ceiling before it stops counting as running."""
def _at_ms(value) -> float | None:
    """A ledger timestamp as epoch milliseconds, or None when it cannot be read."""
    return iso_ms(value)


def running_candidates(home, *, now_ms: float, horizon_s: float,
                       exempt_role: str | None = None) -> dict:
    """Candidates with a wake still running, counted from the ledger's open selections.

    A ``select`` opens an attempt on a candidate; the matching ``outcome`` or ``fallback``
    closes it. An attempt whose wake never reported an outcome (an interrupted wake) stops
    counting once it is older than its own stamped ceiling plus settling grace, or the site
    horizon when the select carries none, so a dead wake cannot hold a candidate at its
    parallelism cap for the site horizon when its own candidate would have been cut far
    sooner (2026-12-13 measurement: 12 never-closed blocker wakes across 10 of 138 at-capacity
    none rows; per-ceiling expiry would have changed 2 of 350 at-capacity verdicts, so most
    cap denials are wakes genuinely still running — the residual risk is a wake dying with
    no outcome row at all, which this bounds at ceiling+grace instead of the site horizon).

    ``exempt_role`` is the interactive role choosing now: its earlier open selections are
    not counted, because the priority lane lets it run above the shared cap anyway and
    counting them would raise the cap it is exempt from (see ``choose``). Every other
    role's selections still count, so a background wake sees the slot the speaker holds.
    """
    counts: dict = {}
    open_at: dict = {}
    path = _dir(home) / LEDGER
    since_ms = now_ms - (horizon_s + RUNNING_SETTLE_GRACE_S) * 1000
    rows, ats = _ledger_decoded(path, since_ms=since_ms) if path.is_file() else ([], [])
    for event, at in zip(rows, ats):
        key, wake = event.get("key"), event.get("wake")
        if not key:
            continue
        if at is None:
            continue
        if event.get("event") == "select":
            if exempt_role is not None and event.get("role") == exempt_role:
                continue
            open_at[(wake, key)] = (at, event.get("ceiling_s"))
        elif event.get("event") in ("outcome", "fallback"):
            open_at.pop((wake, key), None)
    for (_wake, key), (at, ceiling_s) in open_at.items():
        horizon = ceiling_s if _is_num(ceiling_s) and ceiling_s > 0 else horizon_s
        if now_ms - at > (horizon + RUNNING_SETTLE_GRACE_S) * 1000:
            continue
        counts[key] = counts.get(key, 0) + 1
    return counts


UNEXPLAINED_TAIL_ROWS = 2000
"""Ledger tail an unexplained open select is looked for in: a select is explained by any later
row of its wake, and the expiry horizon bounds how far back an unexplained one can be."""


def unexplained_opens(home, *, now_ms: float, horizon_s: float) -> list:
    """Open selections past ceiling+grace whose wake wrote no later row, newest first.

    An expired select stops counting as running (see ``running_candidates``), but it is still
    evidence: a wake that died with no outcome row leaves its slot's work unknown, and every
    detector keys on outcome rows, so nothing else reports it. A select is explained when any
    later row of its wake exists -- a retry's select, a fallback, or an outcome written after
    the timeout -- and unexplained otherwise. A late outcome ends the wake without explaining
    a run past its ceiling, but it is still a row, so it is not reported here; read it from the
    outcome itself. Returns ``(at_ms, role, key, wake)``.
    """
    try:
        rows = ledger_tail_events(_dir(home) / LEDGER, UNEXPLAINED_TAIL_ROWS)
    except FileNotFoundError:
        rows = []
    ats = [_at_ms(row.get("at")) for row in rows]
    latest_row_at: dict = {}
    opens: dict = {}
    for event, at in zip(rows, ats):
        wake = event.get("wake")
        if not isinstance(wake, str) or at is None:
            continue
        latest_row_at[wake] = max(latest_row_at.get(wake, at), at)
        if event.get("event") == "select":
            opens[(wake, event.get("key"))] = (at, event.get("ceiling_s"), event.get("role"))
        elif event.get("event") in ("outcome", "fallback"):
            opens.pop((wake, event.get("key")), None)
    found = []
    for (wake, key), (at, ceiling_s, role) in opens.items():
        horizon = ceiling_s if _is_num(ceiling_s) and ceiling_s > 0 else horizon_s
        if now_ms - at <= (horizon + RUNNING_SETTLE_GRACE_S) * 1000:
            continue
        if latest_row_at.get(wake, at) > at:
            continue
        found.append((at, role, key, wake))
    found.sort(key=lambda row: row[0], reverse=True)
    return found


PACE_MIN_WINDOW_MS = 24 * 3600 * 1000
"""Only windows of a day or longer are paced: a short window refills before pacing could matter."""


def pace_floor(window: dict, now_ms: float) -> float:
    """Share of a long window still ahead in time, or zero when it cannot be paced."""
    duration = window.get("duration_ms")
    if not _is_num(duration) or duration < PACE_MIN_WINDOW_MS:
        return 0.0
    reset = policy._parse_reset(window.get("reset_at"))
    if reset is None:
        return 0.0
    return max(0.0, min((reset - now_ms) / duration, 1.0))


ROUTERAI_MIN_BALANCE = 0.1  # RouterAI credits; less than this cannot carry a wake


def _eligible(role: str, cand: dict, status, now_ms) -> tuple[bool, str]:
    if cand.get("free") is True:
        return True, "free model (no account window to read; failures cool it off)"
    if _is_safety_net(cand):
        return True, "Claude subscription safety net (no account window read in the router)"
    if _no_window(cand):
        return True, "qwen login (no account window read in the router)"
    if not cand["account"] and model_provider(cand["model"]) == "routerai":
        # Pay-as-you-go: no window to read, so the balance is the whole admission rule.
        balance = (status or {}).get("routerai_balance")
        if balance is None:
            return False, "routerai balance unreadable (absent, stale or negative)"
        if balance < ROUTERAI_MIN_BALANCE:
            return False, f"routerai balance {balance:g} below {ROUTERAI_MIN_BALANCE:g}"
        return True, f"routerai balance {balance:g}"
    alias = cand["account"]
    if status is None:
        return False, "live account status unavailable"
    if not alias:
        # No account named: no registry row can exist for it, so say that rather than
        # reporting a row for "None" as missing (nvidia routes, 2026-12-18).
        return False, "no account named (the route declares no account and reads no window)"
    row = (status.get("accounts") or {}).get(alias)
    if not isinstance(row, dict):
        return False, f"{alias} is not in the account registry"
    if row.get("state") != "FRESH":
        return False, f"{alias} {row.get('state')}: {row.get('reason') or 'no fresh reading'}"
    route = {"provider": row.get("provider"), "alias": alias, "model": cand["model"],
             "effort": "high", "runner": cand["engine"]}
    # reserve_pct: the share of a window kept back from routing. Unset keeps the policy default (0.15); an owner
    # who has decided to spend a subscription closer to its limit sets it per candidate in routes.json.
    reserve = {"reserve_pct": cand["reserve_pct"]} if cand.get("reserve_pct") is not None else {}
    result = policy.decide(role=role, status=status, allowlist={role: [route]},
                           current_route=None, now_ms=now_ms, reservations=None, **reserve)
    if result.get("decision") != "select":
        return False, f"{alias} {result.get('decision')}: {result.get('reason')}"
    if cand.get("pace") is True:
        # A paced route needs the weekly reading itself. A provider row with only a short window
        # (no long window to pace) must not fall through as if the week were unpaced.
        windows = row.get("windows") or []
        if not any(_is_num(w.get("duration_ms")) and w["duration_ms"] >= PACE_MIN_WINDOW_MS for w in windows):
            return False, f"{alias} weekly reading absent: paced route holds without it"
        for window in windows:
            floor = pace_floor(window, now_ms)
            remaining = window.get("remaining_fraction")
            if floor > 0 and _is_num(remaining) and remaining <= floor:
                name = window.get("limit") or window.get("window") or "window"
                return False, (
                    f"{alias} {name} pace: {remaining:.1%} quota remaining, "
                    f"{floor:.1%} of window left"
                )
    return True, result.get("reason") or f"{alias} healthy"


def choose(role: str, candidates: list, status, cooling: dict, now_ms: float,
           exclude: frozenset = frozenset(), running: dict | None = None,
           credential_ok=None, retired: frozenset = frozenset()) -> dict:
    """Pure choice: the first candidate that is not excluded, retired, not cooling and admitted.

    The trail keeps every candidate's verdict, not only those before the pick, so a later
    per-role shadow comparison can read the runner-ups. ``selected`` marks the chosen entry.
    """
    trail = []
    picked = None
    for c in candidates:
        key = candidate_key(c)
        try:
            refuse_banned_model(c["model"])
        except ValueError as exc:
            trail.append({"key": key, "verdict": "skipped", "reason": str(exc)})
            continue
        if key in retired:
            trail.append({"key": key, "verdict": "skipped", "reason": "retired in routes.json"})
            continue
        if key in exclude:
            trail.append({"key": key, "verdict": "tried-this-wake"})
            continue
        until = max((v for v in (cooling.get(key), cooling.get(role_key(role, key)))
                     if isinstance(v, (int, float))), default=None)
        if until is not None and until > now_ms:
            trail.append({"key": key, "verdict": "cooling", "until": _iso(until)})
            continue
        cap = c.get("max_parallel")
        priority_lane = False
        live = 0
        if cap is not None and running:
            live = running.get(key, 0)
            if live >= cap:
                if role in INTERACTIVE_ROLES:
                    # The room speaker keeps its own priority lane above every
                    # shared max_parallel cap: background wakes saturating the
                    # shared key must not push a spoken call onto a fallback.
                    # The role's own wake lock still allows only one wake of it.
                    priority_lane = True
                else:
                    trail.append({"key": key, "verdict": "at-capacity",
                                  "reason": f"{live} running wake(s) reach the cap of {cap}"})
                    continue
        if credential_ok is not None and not credential_ok(c):
            trail.append({"key": key, "verdict": "skipped", "reason": "provider credential unavailable"})
            continue
        ok, reason = _eligible(role, c, status, now_ms)
        entry: dict = {"key": key, "verdict": "eligible" if ok else "skipped", "reason": reason}
        if ok and priority_lane:
            entry["priority_lane"] = True
            entry["reason"] = f"{reason}; interactive priority lane above shared cap {cap} ({live} running)"
        trail.append(entry)
        if ok and picked is None:
            picked = c
            entry["selected"] = True
    if picked is not None:
        return {"decision": "select", "candidate": picked, "key": candidate_key(picked),
                "trail": trail}
    return {"decision": "none", "candidate": None, "key": None, "trail": trail}


def _admit(home, role: str, candidates: list, *, status, now_ms: float, exclude: frozenset,
           horizon_s: float, soft_s: float, event: dict, credential_ok=None) -> dict:
    """Choose a candidate and open its ``select`` in one locked step.

    The live count of running wakes, the choice and the ``select`` append share the routing state lock.
    Read separately, two wakes could both see a route at zero running and both open the same
    one-slot candidate (replay: two full idle wakes, ``max_parallel: 1``, ledger select,select).

    The select's ``ceiling_s`` is the cut the attempt can actually reach, the same rule
    ``RoutedEngine.hard_cap`` applies: a candidate cap below the soft deadline does not shorten the
    run (the engine is cut at the soft deadline), so it must not shorten the stamp either, or a
    still-running wake stops counting against ``max_parallel`` before it ends (2026-12-13: novice
    routes carry 1500 s caps under the 1800 s deadline).
    """
    with _state_lock(home):
        cooling = _load_state(home)["cooling"]
        running = running_candidates(home, now_ms=now_ms, horizon_s=horizon_s,
                                     exempt_role=_exempt_role(role))
        choice = choose(role, candidates, status, cooling, now_ms, exclude=exclude, running=running,
                        credential_ok=credential_ok, retired=retired_keys(load_routes(home)))
        if choice["candidate"] is not None:
            cand = choice["candidate"]
            limit = min(soft_s, cand["timeout_s"]) if cand.get("timeout_s") else soft_s
            ceiling = cand.get("hard_timeout_s")
            cap = min(float(ceiling), float(horizon_s)) if _is_num(ceiling) and ceiling > 0 else float(horizon_s)
            record(home, {"role": role, "event": "select", "key": choice["key"],
                          "trail": choice["trail"], **event, "ceiling_s": max(float(limit), cap)}, now_ms=now_ms)
    return choice


def _free_roster(home, role: str, now: float) -> tuple[list, dict]:
    """Intersect the role's current free roster with fresh budget ledger evidence."""
    try:
        routes = load_routes(home) or {}
    except (OSError, TypeError, ValueError):
        return [], {}
    candidates = [c for c in routes.get("roles", {}).get(role, []) if c.get("free") is True]
    if not candidates:
        return [], routes
    keys = yielding.fresh_free_keys(home, now)
    return [c for c in candidates if candidate_key(c) in keys], routes


def _exempt_role(role: str) -> str | None:
    """The role whose own open selections are not counted against a shared cap, or None.

    Only the interactive role (the room speaker) has a priority lane above the shared
    ``max_parallel`` cap. Its earlier open selections are excluded from the running count
    so that re-entering the lane does not raise the cap it is exempt from: without this,
    two speaker wakes open at once made a cap-1 key read "2 running" to every background
    role, halving the slots they saw (2026-12-22).
    """
    return role if role in INTERACTIVE_ROLES else None


def _route_credential_ok(routes: dict):
    """The same credential gate ``RoutedEngine._credential_ok`` applies at admission.

    A free route in ``routes.json`` whose provider has no local credential is not capacity:
    admission skips it with "provider credential unavailable" (2026-12-21: openrouter free
    routes stayed in every roster with OPENROUTER_API_KEY unset and bought owed's
    spontaneous admission and the short idle pace, then every wake ended waiting).
    """
    extra = routes.get("env") if isinstance(routes.get("env"), dict) else {}
    env = dict(os.environ, **extra)
    cache: dict[str, bool] = {}

    def ok(cand: dict) -> bool:
        if cand.get("engine") != "omp":
            return True
        provider = model_provider(cand["model"])
        if provider not in cache:
            cache[provider] = credential_available(cand["model"], env)
        return cache[provider]
    return ok


def has_free_route(home, role: str, *, now: float, require_slot: bool) -> bool:
    """Check free capacity for admission, or fresh roster evidence for future pacing.

    The cooling table is read in both modes: a free route in a provider cool-off is not
    capacity, so it must not buy the short idle pace either (2026-12-19). The provider
    credential gate is read in both modes too: a route whose engine credential is missing
    cannot admit a wake, so it is not free capacity (2026-12-21).
    """
    now_ms = now * 1000
    candidates, routes = _free_roster(home, role, now)
    if not candidates:
        return False
    try:
        cooling = _load_state(home)["cooling"]
        running = {}
        if require_slot and any(c.get("max_parallel") is not None for c in candidates):
            running = running_candidates(home, now_ms=now_ms, horizon_s=routes["hard_timeout_s"],
                                         exempt_role=_exempt_role(role))
        return choose(role, candidates, None, cooling, now_ms, running=running,
                      retired=retired_keys(routes),
                      credential_ok=_route_credential_ok(routes))["candidate"] is not None
    except (OSError, OverflowError, ValueError):
        return False


def outcome_tally(rows, *, since_ms: float | None = None, now_ms: float | None = None) -> dict:
    """Pure: {candidate key: {"yielded": n, "failed": n, "cuts": n}} from routing-ledger rows.

    With since_ms, only outcome rows stamped at or after that epoch-millisecond time count,
    so an old failure burst stops weighing on the rate once it leaves the window. ``cuts``
    counts the subset of failures recorded as a full-slot cut — ``hard_cap``, ``soft_deadline``
    or ``idle_gap`` (the row's ``cut`` field, or for rows written before the router recorded it, a
    reason carrying the hard-cap literal): the slot was spent with no yield, the shape
    route-burn measures. ``idle_gap`` is the silent run cut at the soft deadline or idle gap: on
    the 2026-12-20 ledger it ended two 1800 s tokenrouter wakes whose last output was 1798 s
    earlier, so it spends the whole slot exactly like a hard cap.

    With now_ms, each failure (and each full-slot cut within it) is split into a recent part
    inside the last :data:`FAILURE_HALF_LIFE_S` and an old part weighted by half per half-life
    elapsed; ``failed`` and ``cuts`` are their sums as floats. A row with no readable timestamp
    keeps full weight in the recent part: missing evidence is not a reason to forgive it.
    """
    tally = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("event") != "outcome":
            continue
        key = row.get("key")
        if not isinstance(key, str):
            continue
        if since_ms is not None or now_ms is not None:
            at = _at_ms(row.get("at"))
        else:
            at = None
        if since_ms is not None:
            if at is None or at < since_ms:
                continue
        if now_ms is not None:
            slot = tally.setdefault(key, {"yielded": 0, "failed": 0.0, "cuts": 0.0,
                                          "failed_recent": 0, "failed_old": 0.0,
                                          "cuts_recent": 0, "cuts_old": 0.0})
        else:
            slot = tally.setdefault(key, {"yielded": 0, "failed": 0, "cuts": 0})
        if row.get("outcome") == "yielded":
            slot["yielded"] += 1
        elif row.get("outcome") == "terminated":
            # The unit was stopped (SIGTERM: TimeoutStartSec/host shutdown); that is host
            # scheduling, not a candidate failure, and must not lower the candidate's rate.
            continue
        else:
            is_cut = ((row.get("cut") in ("hard_cap", "soft_deadline", "idle_gap"))
                      if row.get("cut") else HARD_CAP_REASON in str(row.get("reason") or ""))
            if now_ms is not None:
                age_s = max(0.0, (now_ms - at) / 1000.0) if at is not None else 0.0
                old = age_s > FAILURE_HALF_LIFE_S
                weight = 0.5 ** (age_s / FAILURE_HALF_LIFE_S) if old else 1.0
                if old:
                    slot["failed_old"] += weight
                else:
                    slot["failed_recent"] += 1
                slot["failed"] += weight
                if is_cut:
                    if old:
                        slot["cuts_old"] += weight
                    else:
                        slot["cuts_recent"] += 1
                    slot["cuts"] += weight
            else:
                slot["failed"] += 1
                if is_cut:
                    slot["cuts"] += 1
            # A row written by a router that records the cut kind carries it; older rows have
            # only the free-text reason, so the literal is the fallback (same rule as
            # checks/route-burn.py is_cut). hard_cap, soft_deadline and idle_gap spend the whole
            # slot; a first-output or stall cut is not a slot burn.
    return tally


def rank_candidates(candidates: list, tally: dict) -> list:
    """Pure: reorder by tier (lower first), then measured yield rate (higher first), then roster order.

    The rate is Laplace-smoothed, (yielded + 1) / (attempts + 2), so a candidate with no
    outcomes scores 0.5. With no outcomes at all the roster order is returned unchanged.
    A candidate whose recent outcomes include hard-cap cuts is penalised by its cut share
    (cuts / (cuts + yielded)) so a slot-burning free model ranks below a comparable peer:
    the penalty is scaled by the measured yield rate so a mostly-yielding candidate with one
    cut is not demoted below a no-outcome peer. The input list and its dicts are not modified.

    A slot may carry ``failed_recent`` and ``failed_old`` instead of a plain ``failed``
    (:func:`outcome_tally` with ``now_ms``): a failure older than
    :data:`FAILURE_HALF_LIFE_S` keeps only half its weight per half-life, so a key that
    recovered stops being demoted by an old burst. The cut penalty reads the same aged
    ``cuts_recent``/``cuts_old`` weights: on the routing ledger a cut is followed by another
    cut 4.4% of the time within a day and 0.97%/0.43% in the next two days, so an old burst
    also stops weighing at full strength. Replayed on the routing ledger (2026-12-20): a key
    that failed in the past week but has been clean for a day lost again 0.9% of the time
    (35/3742), near the 0.4% of never-failed keys and far under the 5.5% while its last day
    had failures. The plain ``failed`` and ``cuts`` counts stay the full-weight fallback for
    a caller that passes no clock.
    """
    def score(item):
        index, c = item
        slot = tally.get(candidate_key(c), {})
        yielded = int(slot.get("yielded", 0))
        failed = int(slot.get("failed", 0))
        if "failed_recent" in slot or "failed_old" in slot:
            failed = float(slot.get("failed_recent", 0)) + float(slot.get("failed_old", 0))
        rate = (yielded + 1.0) / (yielded + failed + 2.0)
        cuts = float(slot.get("cuts", 0))
        if "cuts_recent" in slot or "cuts_old" in slot:
            cuts = float(slot.get("cuts_recent", 0)) + float(slot.get("cuts_old", 0))
        cut_basis = cuts + yielded
        if cut_basis:
            rate -= 0.5 * (cuts / cut_basis) * (yielded / (yielded + 1.0))
        return (c.get("tier", 0), -rate, index)
    return [c for _, c in sorted(enumerate(candidates), key=score)]


_LEDGER_ROWS_CACHE: dict = {}  # ledger path -> ((st_mtime_ns, st_size), since_ms, decoded rows, parsed at_ms list)


def _ledger_decoded(path: Path, *, since_ms: float | None = None) -> tuple[list, list]:
    """The ledger's decoded rows and their parsed timestamps, re-read only when the stat changes.

    ``admission`` runs once per owed role on every arm pass and reads the ledger for open
    selections and the outcome tally; re-decoding the whole file each time (8.5 MB, 30k rows,
    ~1.4 s quiet on 2026-12-06; 16 MB, 45k rows on 2026-12-21) starved the producers past
    their start limit (2026-12-06), overran the arm's unit timeout (2026-12-08), and under
    the 19:26Z host fs stall blocked a producer arm tail for >90 s (2026-12-21). Parsing each
    row's ISO timestamp once here, rather than once per running_candidates/measured_tally
    pass, removes ~1.5M datetime parses across one arm tail (2026-12-17). With ``since_ms``,
    the read is limited to the tail that can hold a row stamped at or after that time
    (router_text.ledger_events) and the cache keeps that cutoff, so a caller asking for a
    newer window (running_candidates after measured_tally) reuses the decode without
    touching disk. The stat is taken before the read, so a row appended during the read
    only causes one extra re-read on the next call.
    """
    try:
        st = path.stat()
    except OSError:  # removed between is_file() and stat(): no ledger, no rows
        return [], []
    sig = (st.st_mtime_ns, st.st_size)
    cached = _LEDGER_ROWS_CACHE.get(str(path))
    if cached is not None and cached[0] == sig:
        covered_since, rows, ats = cached[1], cached[2], cached[3]
        if since_ms is None:
            if covered_since is None:
                return rows, ats
        elif covered_since is None or since_ms >= covered_since:
            keep = [index for index, at in enumerate(ats) if at is not None and at >= since_ms]
            if len(keep) == len(rows):
                return rows, ats
            return [rows[index] for index in keep], [ats[index] for index in keep]
    rows = list(ledger_events(path, since_ms=since_ms))
    ats = [_at_ms(row.get("at")) for row in rows]
    _LEDGER_ROWS_CACHE[str(path)] = (sig, since_ms, rows, ats)
    return rows, ats


def _ledger_rows(path: Path) -> list:
    """The ledger's decoded rows, from the stat-cached decode."""
    return _ledger_decoded(path)[0]


LOCAL_STARTUP_FIELDS = ("startup_s", "omp_log_first_s", "omp_log_last_s", "session_s", "startup_phase_s")


def first_output_local_startup(detail: dict | None, bound_s: float = FIRST_OUTPUT_S) -> bool:
    """True when a first-output cut's own timing shows local startup used half the bound.

    A first-output cut normally cools the candidate globally as provider silence. omp's
    startup timing is the counter-evidence: normal starts reach ``provider proxy resolved``
    in about 2 s, but under host contention the same local steps took 32-127 s on 2026-12-17
    (03:00Z, 05:46Z, 13:46Z bursts; the docs attempt cut at 03:03Z had resolved at 127 s).
    When any observed local milestone reached half the first-output bound, the provider had
    at most half the budget (or none, when ``startup_s`` reached the bound), so the cut is
    not evidence that the provider was silent. A cut that killed the process before
    ``provider proxy resolved`` has no ``startup_s``; its markers can all stay below half
    the bound (the 03:00Z docs start was 16.8 s to the first log line, 26.0 s to the session
    event and 46 s to its last stall notice), so ``omp_log_last_s`` records the last line omp
    logged before resolution: local startup was still running when the process wrote it, and
    seeing that line at or past half the bound is the same evidence. Missing markers stay
    absent (UNKNOWN) and leave the ordinary cool-off in force.
    """
    if not isinstance(detail, dict):
        return False
    floor = float(bound_s) / 2.0
    for field in LOCAL_STARTUP_FIELDS:
        value = detail.get(field)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= floor:
            return True
    return False


def _outcome_rows(path: Path) -> list:
    """The ledger's outcome rows, from the stat-cached decode."""
    return [row for row in _ledger_rows(path) if row.get("event") == "outcome"]


def measured_tally(home, *, now_ms: float, window_s: float = TALLY_WINDOW_S) -> dict:
    """The trailing-window outcome counts that :func:`rank_candidates` reads, from the routing ledger.

    The ledger is the same one :func:`choose` appends to; only outcome rows inside the window count,
    so a candidate that failed a burst a month ago starts clean once the burst leaves the window.
    ``now_ms`` also ages the failures inside the window, full-slot cuts included: an old
    burst weighs less than a fresh one (see :func:`outcome_tally` and
    :data:`FAILURE_HALF_LIFE_S`), so a recovered key ranks back up before the whole week has
    passed.
    """
    path = _dir(home) / LEDGER
    since = now_ms - window_s * 1000
    rows, ats = _ledger_decoded(path, since_ms=since) if path.is_file() else ([], [])
    recent = [row for row, at in zip(rows, ats)
              if row.get("event") == "outcome" and at is not None and at >= since]
    return outcome_tally(recent, now_ms=now_ms)


def ranked_candidates(home, role: str, routes: dict, *, now_ms: float) -> list:
    """The role's candidates in selection order: roster tier first, then measured yield rate."""
    return rank_candidates(routes["roles"][role], measured_tally(home, now_ms=now_ms))


def _is_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _budget_windows(windows, now) -> tuple[list, list]:
    """The budget.json windows of one account in the window shape :mod:`engine_policy` reads.

    The file keys its windows by label (``5h``, ``7d``) and stores ``remaining`` and an
    epoch ``reset_at``; the policy iterates window rows with ``remaining_fraction`` and an
    ISO ``reset_at``. Known fixed-length labels also carry their duration for pacing.
    A window missing either number is left out rather than guessed at.
    A window the file labels FRESH is re-aged here against ``now``: the producer's label is
    only true at production time, so a window that has since outlived MAX_AGE_S or reset is STALE.
    Returns ``(rows, malformed)``: the names of dropped windows are reported so the account cannot
    be admitted as complete without them (a required window missing a number is not healthy).
    """
    from . import budget_producer
    rows, malformed = [], []
    for name, w in (windows if isinstance(windows, dict) else {}).items():
        if not isinstance(w, dict):
            malformed.append(name)
            continue
        remaining, reset_at = w.get("remaining"), w.get("reset_at")
        if _is_num(remaining) and _is_num(reset_at):
            state = w.get("state")
            if state == "FRESH" and not budget_producer.window_fresh_at(w.get("observed_at"), reset_at, now):
                state = "STALE"
            duration_s = budget_producer.WINDOW_DURATION_S.get(name)
            rows.append({"window": name, "limit": name, "remaining_fraction": float(remaining),
                         "reset_at": _iso(reset_at * 1000), "provider_status": None, "state": state,
                         "duration_ms": duration_s * 1000 if duration_s is not None else None})
        else:
            malformed.append(name)
    return rows, malformed


def _row_state(state, windows: list):
    """An account's state at decision time: a non-FRESH label stands; a FRESH one needs every window still FRESH."""
    if state != "FRESH":
        return state
    if not windows:
        return "UNREADABLE"
    return "FRESH" if all(w["state"] == "FRESH" for w in windows) else "STALE"


def live_status(home):
    """Account windows from ``engine/budget.json``, or None when it is unreadable or too old.

    One source: the budget producer writes the file and its duty owns refetching stale
    provider readings, so the router reads and never computes. A missing, malformed,
    wrong-schema or older-than-``MAX_AGE_S`` file is None (UNKNOWN downstream), never an
    empty reading.
    """
    from . import budget_producer
    try:
        data = load_json(_dir(home) / "budget.json")
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != budget_producer.SCHEMA:
        return None
    produced_at = data.get("produced_at")
    if not _is_num(produced_at) or time.time() - produced_at > budget_producer.MAX_AGE_S:
        return None
    return status_from_payload(data)


def status_from_payload(data: dict, now: float | None = None) -> dict | None:
    """The router's status shape from a schema-1 budget payload (shared by live_status and the producer).

    Re-aged at ``now`` (epoch seconds, default the current time): admission never trusts a FRESH label
    the producer wrote earlier."""
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return None
    now = time.time() if now is None else now
    out = {}
    for alias, row in accounts.items():
        if not isinstance(row, dict):
            continue
        windows, malformed = _budget_windows(row.get("windows"), now)
        state, reason = _row_state(row.get("state"), windows), row.get("reason")
        if malformed and state == "FRESH":
            state, reason = "UNREADABLE", "malformed window(s) without remaining/reset_at: " + ",".join(map(str, malformed))
        out[alias] = {"provider": row.get("provider"), "state": state, "reason": reason, "windows": windows,
                      "blocked_until": row.get("blocked_until") if isinstance(row.get("blocked_until"), str) else None}
    result = {"state": "FRESH", "unknowns": data.get("unknowns") or [], "accounts": out}
    routerai = data.get("routerai")
    llm = routerai.get("llm") if isinstance(routerai, dict) else None
    if isinstance(llm, dict) and llm.get("state") == "FRESH" and _is_num(llm.get("balance")):
        result["routerai_balance"] = float(llm["balance"])
    return result


def _windowed(routes: dict) -> bool:
    """True when some candidate reads an account window, so account status is required."""
    return any(c.get("account") for cands in (routes.get("roles") or {}).values() for c in cands)


def assess(routes: dict | None, status, cooling: dict, now_ms: float, running: dict | None = None,
           tally: dict | None = None) -> dict:
    """The engine-routing signal value and its reasons, from pure inputs.

    ``tally`` is :func:`measured_tally`'s outcome counts; the per-role candidate lists are ranked
    with it before choosing, so the reported ``selected`` is the candidate the router would run.
    """
    if routes is None:
        return {"state": "UNKNOWN", "reason": "no engine/routes.json in this site", "roles": {}}
    if status is None and _windowed(routes):
        return {"state": "UNKNOWN", "reason": "live account status unavailable", "roles": {}}
    accounts = (status or {}).get("accounts") or {}
    roles, stale, dead, unmeasured, blocked = {}, [], [], [], []
    cooled = cooling_table(cooling, now_ms, routes.get("cool_off_s", DEFAULT_COOL_OFF_S))
    for role, cands in routes["roles"].items():
        cands = rank_candidates(cands, tally or {})
        choice = choose(role, cands, status, cooling, now_ms, running=running, retired=retired_keys(routes))
        roles[role] = {"selected": choice["key"], "decision": choice["decision"], "trail": choice["trail"]}
        if choice["decision"] == "none":
            dead.append(role)
        for c in cands:
            if not c["account"]:
                continue
            # a windowed candidate whose account row is absent (no collector output) is missing evidence, not a skip
            row = accounts.get(c["account"])
            if not isinstance(row, dict):
                stale.append(f"{c['account']} missing")
            elif row.get("state") == UNREADABLE_STATE:
                # Registered but windowless (no collector can read it): the route holds, which
                # _eligible already enforces. Repeating it as stale evidence turned the whole
                # aggregate UNKNOWN forever and flapped signal-coverage (subq-a, since 2026-12-07).
                if c["account"] not in unmeasured:
                    unmeasured.append(c["account"])
            elif row.get("state") in STALE_STATES:
                # One line per account, not per role: every role names the same codex-a row, and the
                # 14-times-repeated reason read as 14 faults. It also defeated the wake damping in
                # owed.check, which compares the whole reason to decide a repeat is the same fault.
                raw_until = row.get("blocked_until")
                until_ms = policy._parse_reset(raw_until) if isinstance(raw_until, str) else None
                if until_ms is not None and until_ms > now_ms:
                    # A structured, future credential block is known unavailability, not missing
                    # evidence: the account never admits (STALE is skipped) and the route holds for
                    # the other candidates. Mirror the UNREADABLE rule above; a past, malformed or
                    # absent blocked_until still falls through to stale -> UNKNOWN (fail closed).
                    entry = f"{c['account']} blocked until {raw_until}"
                    if entry not in blocked:
                        blocked.append(entry)
                else:
                    stale.append(f"{c['account']} {row.get('state')}")
    if dead:
        return {"state": "RED", "reason": "no working candidate for " + ", ".join(sorted(dead)), "roles": roles, "cooled": cooled,
                "unmeasured": sorted(unmeasured), "blocked": sorted(blocked)}
    if stale:
        return {"state": "UNKNOWN", "reason": "stale or missing windows: " + "; ".join(sorted(set(stale))), "roles": roles, "cooled": cooled,
                "unmeasured": sorted(unmeasured), "blocked": sorted(blocked)}
    if status is None:
        return {"state": "GREEN", "reason": "no candidate reads an account window", "roles": roles, "cooled": cooled,
                "unmeasured": sorted(unmeasured), "blocked": sorted(blocked)}
    reason = "every role has an admitted candidate on fresh windows"
    if unmeasured:
        reason += "; unmeasured accounts (route holds): " + ", ".join(sorted(unmeasured))
    if blocked:
        reason += "; blocked accounts (known unavailable): " + ", ".join(sorted(blocked))
    return {"state": "GREEN", "reason": reason, "roles": roles, "cooled": cooled, "unmeasured": sorted(unmeasured),
            "blocked": sorted(blocked)}


def observe(home, result: dict, *, now: float) -> dict:
    """Observe the ``engine-routing`` signal with an assessment already computed."""
    home = Path(home)
    # steward owns the budget windows that feed routing: subscribe it, with an hourly reoffer, so an
    # UNKNOWN disposition gets a recheck wake instead of lapsing (signal-coverage unserveable-disposition).
    known = set(signal_store.registry(home).get(SIGNAL, {}).get("subscribers", []))
    signal_store.register(home, SIGNAL, max_age=SIGNAL_MAX_AGE, subscribers=sorted(known | {"steward"}),
                          reoffer=SIGNAL_REOFFER_S)
    if result["state"] == "UNKNOWN":
        signal_store.observe_unknown(home, SIGNAL, now=now, reason=result.get("reason", "unknown"), source="engine-router")
    else:
        signal_store.observe(home, SIGNAL, result["state"], now=now, source="engine-router",
                             reason=result.get("reason", ""))
    return result


def publish(home, *, now: float | None = None) -> dict:
    """Compute the routing assessment now and observe the ``engine-routing`` signal."""
    now = time.time() if now is None else now
    try:
        routes = load_routes(home)
    except ValueError as exc:
        result = {"state": "RED", "reason": f"routes file invalid: {exc}", "roles": {}}
    else:
        running = running_candidates(home, now_ms=now * 1000,
                                     horizon_s=routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S))
        result = assess(routes, live_status(home), _load_state(home)["cooling"], now * 1000, running=running,
                        tally=measured_tally(home, now_ms=now * 1000))
    return observe(home, result, now=now)


def wake_runtime_bound(routes, soft_s: float) -> float:
    """The longest runtime any wake candidate in ``routes`` can legally reach.

    The same ceiling ``RoutedEngine.hard_cap`` applies: a candidate is cut at
    ``min(site hard_timeout_s, its own hard_timeout_s)`` when that is above the
    soft deadline, otherwise at the soft deadline. A candidate with no own cap
    falls back to the site horizon. Callers that must outlast a running wake
    (the activation hold) need this bound, not the site horizon: the site
    horizon is the upper limit any candidate could be given, while the route
    table's actual candidates run no longer than the smallest ceiling they carry.
    """
    site = routes.get("hard_timeout_s") if isinstance(routes, dict) else None
    if isinstance(site, bool) or not isinstance(site, (int, float)) or site <= 0:
        site = DEFAULT_HARD_TIMEOUT_S
    soft = float(soft_s)
    longest = soft
    roles = routes.get("roles") if isinstance(routes, dict) else None
    if not isinstance(roles, dict):
        return max(soft, float(site))
    for candidates in roles.values():
        if not isinstance(candidates, list):
            continue
        for cand in candidates:
            if not isinstance(cand, dict):
                continue
            own = cand.get("hard_timeout_s")
            if isinstance(own, bool) or not isinstance(own, (int, float)) or own <= 0:
                cap = float(site)
            else:
                cap = min(float(site), float(own))
            longest = max(longest, cap)
    return longest


class RoutedEngine:
    """An engine whose candidate is chosen at each run from live windows and cool-offs."""
    name = "routed"
    routed = True  # wake.py checks this flag; importing RoutedEngine there would be a cycle

    def __init__(self, home, role: str, routes: dict):
        self.home, self.role = Path(home), role
        self.candidates = routes["roles"][role]
        self.routes = routes
        self.cool_off_ms = routes["cool_off_s"] * 1000
        # A candidate that burns two wakes without yielding is a candidate fault, not a role
        # fault: the repeat cool-off widens to every role and doubles up to four windows.
        self.account_cool_off_ms = routes["account_cool_off_s"] * 1000
        self.rate_limit_cool_off_ms_base = routes.get("rate_limit_cool_off_s", DEFAULT_RATE_LIMIT_COOL_OFF_S) * 1000
        self.rate_limit_cool_off_ms_max = routes.get("max_rate_limit_cool_off_s", MAX_RATE_LIMIT_COOL_OFF_S) * 1000
        self.extra_env = routes.get("env", {})
        self._credentials: dict[str, bool] = {}

    def _credential_ok(self, cand: dict) -> bool:
        if cand.get("engine") != "omp":
            return True
        provider = model_provider(cand["model"])
        if provider not in self._credentials:
            # run launches the engine with dict(wake env, **route env): the route table overrides the
            # wake process environment, and both are visible to the engine. Read that same merge,
            # not one side of it, so admission never rejects a key the engine would receive.
            self._credentials[provider] = credential_available(cand["model"], dict(os.environ, **self.extra_env))
        return self._credentials[provider]


    def _admission_inputs(self, now: float, spontaneous_only: bool):
        """Return the roster, status and route table used by both admission and execution."""
        free_only = spontaneous_only and not owed._budget_green(self.home, now, self.role)
        if free_only:
            roster, routes = _free_roster(self.home, self.role, now)
            status = None
        else:
            roster, routes = self.candidates, self.routes
            status = live_status(self.home)
        scope = {"free_only": True} if free_only else {}
        return roster, routes, status, scope

    def admission(self, *, now: float | None = None, spontaneous_only: bool = False) -> dict:
        """Read-only choice using the same roster, cooling and capacity inputs as ``run``.

        This never opens a routing-ledger selection. The wake uses it before dispatch so an
        unavailable model leaves the work owed instead of creating a failed wake. ``run``
        still performs the locked selection immediately before launching the engine.
        """
        now = time.time() if now is None else now
        now_ms = now * 1000
        roster, routes, status, _scope = self._admission_inputs(now, spontaneous_only)
        ranked = rank_candidates(roster, measured_tally(self.home, now_ms=now_ms))
        running = running_candidates(self.home, now_ms=now_ms,
                                     horizon_s=routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S),
                                     exempt_role=_exempt_role(self.role))
        return choose(self.role, ranked, status, _load_state(self.home)["cooling"], now_ms,
                      running=running, credential_ok=self._credential_ok, retired=retired_keys(routes))

    def preview(self, *, cwd, spontaneous_only: bool = False) -> dict:
        """The candidate admission would choose now and the argv it would launch, read-only.

        Uses the same roster, cooling, capacity and credential inputs as ``run`` but opens
        no ledger selection and starts nothing. Raises EngineUnavailable when no
        candidate is admissible, with the same message the wake would wait on.
        """
        from .engine_errors import EngineUnavailable
        now = time.time()
        choice = self.admission(now=now, spontaneous_only=spontaneous_only)
        if choice["candidate"] is None:
            raise EngineUnavailable(f"no working engine candidate for {self.role}")
        cand = choice["candidate"]
        report = self._build(cand).preview(cwd=cwd)
        report.update(routed=True, key=choice["key"], reason=choice.get("reason"),
                      trail=choice["trail"])
        return report

    def cooling_reset(self, *, now: float) -> float | None:
        """The latest provider-stated cooling end among this role's candidates, or None.

        Only a provider-stated reset is worth waiting for: a quota exhaustion, the
        free-models daily cap or a ``Retry-After``. ``_cool(stated=True)`` is the only
        writer of such an entry. The router's own backoff (the timeout doubling,
        a rate-limit backoff, a plain rejection) is an ordinary retry, so the normal
        recheck stays; ``_cool`` marks each of those in ``self_cooling`` at the write,
        and this reads the mark rather than inferring it from values. Inference was
        the defect the review named on 9fabe6b75f0e: a success clears
        ``timeout_expiry`` for every start time but keeps a cooling entry newer than
        its start (``_clear``), so one overlapping success left a role timeout with
        no expiry to compare against and the wake waited out its own 30 min window
        as if the provider had stated it. Every candidate must be out for a stated
        reset: one ordinary retry is enough to recheck normally. ``wake.py`` calls
        this through the engine object: importing the router from wake would be a
        cycle, and a function-level import there runs under the dispatch lock.

        Entries written before the marker existed carry none: they are read the old
        way (one equal to its candidate's ``timeout_expiry``, or inside the longest
        self-computed rate-limit window) so an upgrade does not start waiting out
        the backoff it used to ignore.
        """
        try:
            state = _load_state(self.home)
        except (OSError, ValueError):
            return None
        cooling, expiry = state["cooling"], state["timeout_expiry"]
        # None: a record written before the marker existed, read by the old value rule.
        legacy = state["self_cooling"] is None
        marks = state["self_cooling"] or {}
        ends: list[float] = []
        for cand in self.candidates:
            key = candidate_key(cand)
            role_end = cooling.get(role_key(self.role, key))
            ends_for_candidate = []
            for entry_key, end in ((key, cooling.get(key)), (role_key(self.role, key), role_end)):
                if not isinstance(end, (int, float)):
                    continue
                if entry_key in marks:
                    continue
                if legacy and expiry:
                    if end == expiry.get(key) or (end == role_end and isinstance(expiry.get(key), (int, float))
                                                   and end < expiry[key]):
                        continue
                ends_for_candidate.append(float(end))
            if not ends_for_candidate:
                return None
            ends.append(max(ends_for_candidate))
        if not ends or any(end <= now * 1000 for end in ends):
            return None
        latest = max(ends) / 1000
        if latest - now <= self.rate_limit_cool_off_ms_max / 1000:
            return None
        return latest

    def _build(self, cand: dict):
        from .engine_claude import ClaudeEngine
        from .engine_omp import OmpEngine
        if cand["engine"] == "claude":
            return ClaudeEngine(cand["model"])
        if cand["engine"] == "codex":
            from .engine_codex import CodexEngine
            return CodexEngine(cand["model"], thinking=cand.get("thinking"))
        if cand["engine"] == "qwen":
            from .engine_qwen import QwenEngine
            return QwenEngine(cand["model"])
        return OmpEngine(cand["model"], thinking=cand.get("thinking"),
                         interactive=self.role in INTERACTIVE_ROLES)

    def _daily_cap_siblings(self, cand: dict) -> list:
        """Routes the free-models-per-day cap also refuses: ``cand`` and every free route on its provider.

        The cap is one provider's daily free allowance, so each free model from that provider fails the
        same way. Free routes from other providers, and paid routes including ones on the same account,
        have their own windows and stay in service.
        """
        provider = _free_provider(cand)
        free = [c for roles in (self.routes.get("roles") or {}).values() for c in roles
                if c.get("free") is True and _free_provider(c) == provider]
        return [cand] + free

    def _cool(self, cand: dict, now_ms: float, *, role_only: bool = False, off_ms: float | None = None,
              force: bool = False, stated: bool = False) -> float:
        """Persist a cool-off and return the seconds it actually covers, measured from ``now_ms``.

        ``_raise_cooling`` keeps a later existing window, so the returned span can exceed the
        requested ``off_ms``; callers that record a cool-off row must use this value, not the
        requested window, to name what was persisted.
        """
        # The Claude safety net is never cooled: a cooled last candidate leaves the role with no engine.
        # A quota exhaustion is the one exception. The account is demonstrably spent, so leaving the net
        # first in the roster only makes every wake pay the same failure before it falls through.
        # The cool-off is bounded, so the net returns when the provider says the window resets.
        #
        # ``stated`` says the window is the provider's own (a quota reset, a daily cap or a
        # Retry-After). Every other call is the router's own backoff and is marked in
        # ``self_cooling`` so ``cooling_reset`` never waits for it; the mark is written here,
        # at the single place that writes ``cooling``, rather than inferred later.
        if _is_safety_net(cand) and not force:
            return 0.0
        key = candidate_key(cand)
        with _state_lock(self.home):
            state = _load_state(self.home)
            cooling_key = role_key(self.role, key) if role_only else key
            requested = off_ms or self.cool_off_ms
            until_req = now_ms + requested
            until_ms = _raise_cooling(state, cooling_key, until_req, now_ms, stated=stated)
            _save_state(self.home, state)
        if until_ms == until_req:
            return requested / 1000
        return max(0.0, (until_ms - now_ms) / 1000)

    def _cool_safe(self, cand: dict, now_ms: float, **kw) -> tuple[float, str | None]:
        """Persist a cool-off for a fallback row; a failed state write must not drop the row.

        ``_cool`` takes the state lock and writes the routing state, either of which can raise
        OSError. The fallback branches run after a failure with no effect, so the ledger row
        must still be recorded and the wake must still fall through to the next candidate;
        the failure is returned as row evidence (``cool_error``) with 0.0 seconds persisted.
        """
        try:
            return self._cool(cand, now_ms, **kw), None
        except OSError as exc:
            return 0.0, f"{type(exc).__name__}: {exc}"[:200]

    def quota_cool_off_ms(self, engine, now_ms: float) -> float:
        """How long a spent account stays out, from the reset the provider named when it named one.

        A provider that says when its window resets is trusted up to a bound: the message can be
        stale, so a far-off reset must not take the net out of service for a year. Without a stated
        reset the site's own account window applies.
        """
        reset = getattr(engine, "reset_at", None)
        if isinstance(reset, (int, float)) and not isinstance(reset, bool):
            left = reset * 1000 - now_ms
            if left > 0:
                return min(left, MAX_QUOTA_COOL_OFF_S * 1000)
        return self.account_cool_off_ms

    def _clear(self, key: str, since_ms: float | None = None) -> None:
        # A success clears only the cool-offs written before the wake that succeeded started. A wake that
        # overlaps a failure says nothing about the candidate after it: on 2026-12-07 a field-review yield
        # that started at 23:11:47 erased the no-yield cool-off that pub wrote at 23:21:59, and pub was
        # routed back to the same silent candidate at 23:24:27.
        with _state_lock(self.home):
            state = _load_state(self.home)
            hit = []
            for k in (key, role_key(self.role, key)):
                if k in state["cooling"] and (since_ms is None or state["cooled_at"].get(k, 0) <= since_ms):
                    hit.append(state["cooling"].pop(k))
                    state["cooled_at"].pop(k, None)
                    _marks(state).pop(k, None)
            # A candidate that worked resets the role's rate-limit backoff. It does NOT erase
            # the timeout repeat count or cut_history: on 2026-12-20 inkling-2-mini yielded on
            # 14 of 19 wakes yet burned 5 hard-cap cuts (66% of engine time); each yield wiped
            # the history, so every new role read past==0, paid its own 2100 s cut and cooled
            # only itself for 30 min. The cut history ages out after CUT_HISTORY_S on its own.
            # A success also resets the rate-limit backoff, but only the counts written before the
            # wake that succeeded started: a wake that overlaps a refusal says nothing about the
            # route after it (review finding on ea51b2c03). Without the guard an older wake's
            # yield wiped a newer shared refusal count, and the next role paid a fresh 151-300 s
            # refusal -- the herding the shared count exists to stop.
            cleared = False
            for k in (role_key(self.role, key), key):
                at = state["rate_limit_at"].get(k)
                if k not in state["rate_limits"] or (since_ms is not None and at is not None
                                                   and at > since_ms):
                    continue
                state["rate_limits"].pop(k, None)
                state["rate_limit_expiry"].pop(k, None)
                state["rate_limit_at"].pop(k, None)
                cleared = True
            if any(v is not None for v in hit) or cleared:
                _save_state(self.home, state)

    def rate_limit_cool_off_ms(self, role: str, key: str, *, wake: str | None = None,
                               shared: bool = False) -> float:
        """The cool-off a rate-limited candidate gets, doubling with each repeat, jittered.

        The first rate limit waits a few minutes, the next waits twice as long: a provider that
        keeps answering 429 for the same role is backing off, and a role that waits longer than
        the site-wide window would idle for half an hour over one refusal. A role-scoped count
        is kept only while its window runs, so a count whose window expired starts over (unlike
        a no-yield cut count, which stays a repeat for ``CUT_HISTORY_S``): the refusal after a
        full wait is a new attempt, not a repeat, so a Nov burst cannot leave the next single
        refusal at the cap. ``shared`` marks a free route every role shares: its count is keyed
        by the candidate and kept for ``SHARED_RATE_LIMIT_HISTORY_S`` so refusals by peer roles
        escalate the backoff instead of each role paying a fresh first refusal.

        The wait is jittered between half the doubling value and the value itself, keyed by the
        wake: roles refused by one shared account leave cool-off together, and without a spread
        they retry together. Measured on the routing ledger (2026-11-09..12-14): 24 of 68
        post-cool-off bursts had more than one role selecting within 2 minutes, and those herd
        selects were refused again 40-50% of the time against a 0.9% baseline. The wake key makes
        one wake's retry reproducible while two wakes spread apart. The expiry stamped here is
        the wait the caller writes to ``cooling`` (or the shared history, which keeps the count
        across roles after that cooling ends).
        """
        now_ms = time.time() * 1000
        with _state_lock(self.home):
            state = _load_state(self.home, now_ms)
            pair = key if shared else role_key(role, key)
            past = state["rate_limits"].get(pair, 0)
            off = min(self.rate_limit_cool_off_ms_base * (2 ** past), self.rate_limit_cool_off_ms_max)
            wait = _jittered_ms(off, wake)
            state["rate_limits"][pair] = past + 1
            state["rate_limit_at"][pair] = now_ms
            state["rate_limit_expiry"][pair] = now_ms + (max(wait, SHARED_RATE_LIMIT_HISTORY_S * 1000)
                                                         if shared else wait)
            _save_state(self.home, state)
        return wait

    def _cool_after_failure(self, cand: dict, now_ms: float, *, timed_out: bool, silent: bool = False) -> tuple[float, int]:
        """Persist the cut, its repeat count and the matching timeout/no-yield cool-off together.

        Returns the cool-off actually written (0.0 for the safety net, which is never cooled) and
        the repeat count. The count comes from the candidate's cut history inside
        ``CUT_HISTORY_S`` (see ``_load_state``), so a candidate cut again by another role inside
        that window is a repeat: it gets the doubled window under the candidate's global key, and
        no role may select it. Before the history, a candidate cut every 40-130 min read
        ``past == 0`` each time and every new role paid its own first cut (qwen4-35b-a3b, four
        2100 s slots on 2026-12-19; sensenova-6.9-flash, eight cuts on 18 Dec).

        A cut of the same candidate inside ``SAME_OUTAGE_S`` of the incident's first cut does
        not add a repeat: concurrent wakes hit by one provider stall (2026-12-22 16:29Z and
        21:11/21:13Z) share one count and keep the first cut's timestamp, so the window does
        not slide while an outage lasts.
        """
        key = candidate_key(cand)
        with _state_lock(self.home):
            state = _load_state(self.home, now_ms)
            past = state["timeouts"].get(key, 0)
            prior = next((row for row in state["cut_history"] if _row_key(row) == key), None)
            same_incident = prior is not None and now_ms - _row_at(prior) <= SAME_OUTAGE_S * 1000
            if same_incident:
                # A concurrent wake cut the same candidate inside the same-outage window: one
                # provider incident, so keep the repeat count and the incident's first timestamp.
                repeats = past if past > 0 else 1
                off = self.cool_off_ms * (2 ** min(repeats - 1, 2))
            else:
                off = self.cool_off_ms * (2 ** min(past, 2))
                repeats = past + 1
                state["timeouts"][key] = repeats
                state["cut_history"] = [row for row in state["cut_history"] if _row_key(row) != key] + [
                    {"key": key, "at": now_ms, "role": self.role}]
            state["timeout_expiry"][key] = now_ms + off
            written = 0.0
            if not _is_safety_net(cand):
                cooling_key = role_key(self.role, key) if (timed_out and repeats == 1 and not silent) else key
                until_req = now_ms + off
                until_ms = _raise_cooling(state, cooling_key, until_req, now_ms, stated=False)
                written = off if until_ms == until_req else max(0.0, until_ms - now_ms)
            _save_state(self.home, state)
        return written, repeats

    def _observe(self, now_ms: float) -> None:
        """Re-assess the signal against current evidence, not the snapshot that chose the candidate.

        Selection legitimately uses the status read at launch; publishing that snapshot minutes
        later would report stale windows as UNKNOWN even after the producer refreshed them.
        """
        status = live_status(self.home)
        running = running_candidates(self.home, now_ms=now_ms,
                                     horizon_s=self.routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S),
                                     exempt_role=_exempt_role(self.role))
        result = assess(self.routes, status, _load_state(self.home)["cooling"], now_ms, running=running,
                        tally=measured_tally(self.home, now_ms=now_ms))
        observe(self.home, result, now=now_ms / 1000)

    def hard_cap(self, limit: float, cand: dict) -> float | None:
        """The total runtime this candidate may reach, or None when the deadline is fixed.

        The cap is the smaller of the site's global ``hard_timeout_s`` and the candidate's own, and
        only applies when it is above the soft deadline: a wake that is still producing output may
        run past the soft deadline, an idle one is cut on time (operator DM 298902).
        """
        caps = [value for value in (self.routes.get("hard_timeout_s"), cand.get("hard_timeout_s"))
                if isinstance(value, (int, float))]
        if not caps:
            return None
        cap = float(min(caps))
        return cap if cap > limit else None

    def _tell_cut(self, prompt_file, base: str | None, timeout: float, cut: float) -> None:
        """State this candidate's own cut in the prompt when it is not the one the dossier planned.

        The dossier is written before a candidate is chosen and states the earliest cut of any of them, so a
        candidate allowed to run longer paced itself to the wrong clock. Rebuilt from ``base`` for every
        candidate, so a fallback never inherits the previous correction.
        """
        if base is None:
            return
        from . import dossier
        planned = int(dossier.engine_ceiling(self.home, self.role, timeout) // 60)
        minutes = int(cut // 60)
        text = base
        if minutes != planned:
            text += (f"\n## Time budget for this engine\n\nCorrection to the time budget above: on the engine "
                     f"running this wake it is cut at {minutes} minutes, not {planned}. Plan against {minutes} and "
                     f"yield by minute {max(1, minutes - 5)} at the latest.\n")
        Path(prompt_file).write_text(text, encoding="utf-8")

    def run(self, prompt_file, *, env, cwd, timeout, on_start=None, spontaneous_only=False,
            on_select=None) -> int:
        key_wake = env.get("MISHE_WAKE_KEY")
        started_ms = time.time() * 1000
        tried: set = set()
        prompt = Path(prompt_file)
        base = None
        while True:
            now = time.time()
            now_ms = now * 1000
            roster, routes, status, scope = self._admission_inputs(now, spontaneous_only)
            ranked = rank_candidates(roster, measured_tally(self.home, now_ms=now_ms))
            choice = _admit(self.home, self.role, ranked, status=status, now_ms=now_ms,
                            exclude=frozenset(tried), horizon_s=routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S),
                            soft_s=timeout,
                            event={"wake": key_wake, "tried": sorted(tried), **scope},
                            credential_ok=self._credential_ok)
            if choice["candidate"] is None:
                record(self.home, {"role": self.role, "event": "none", "wake": key_wake,
                                   "trail": choice["trail"], **scope},
                       now_ms=now_ms)
                self._observe(now_ms)
                raise EngineUnavailable(f"no working engine candidate for {self.role}")
            cand, key = choice["candidate"], choice["key"]
            if on_select is not None:
                on_select(cand)
            if base is None:
                base = prompt.read_text(encoding="utf-8") if prompt.is_file() else None
            engine = self._build(cand)
            limit = min(timeout, cand["timeout_s"]) if cand.get("timeout_s") else timeout
            hard = self.hard_cap(limit, cand)
            attempt = {"role": self.role, "wake": key_wake, "key": key, "ceiling_s": hard or limit}
            try:
                self._tell_cut(prompt_file, base, timeout, attempt["ceiling_s"])
                engine_env = dict(env, **self.extra_env)
                # The caller's PATH wins: it carries the site bin and the per-wake tool guards
                # (the GNU grep and systemctl shims), and a route table that restates PATH must not drop a guard.
                # Every other route value still overrides the wake environment.
                if env.get("PATH"):
                    engine_env["PATH"] = env["PATH"]
                with _outcome_on_sigterm(self.home, attempt):
                    code = engine.run(prompt_file, env=engine_env, cwd=cwd, timeout=limit,
                                      on_start=on_start, hard_timeout=hard)
            except EngineExhausted as exc:
                # The account is out of quota: no effect, and every role on that account would fail the same
                # way, so cool the account key (shared by all roles) for a window rather than a role retry.
                now = time.time() * 1000
                off = self.quota_cool_off_ms(engine, now)
                persisted, cool_error = self._cool_safe(cand, now, off_ms=off,
                                                        force=_is_safety_net(cand), stated=True)
                row = {**attempt, "event": "fallback",
                       "reason": f"quota: {exc}", "scope": "account",
                       "cool_off_s": persisted}
                if cool_error:
                    row["cool_error"] = cool_error
                record(self.home, row, now_ms=now)
                tried.add(key)
                continue
            except EngineRateLimited as exc:
                # A rate limit is refusal-class: no tool call ran, so the wake falls through at once.
                now = time.time() * 1000
                parsed = retry_after_ms(exc)
                shared_free = cand.get("free") is True
                if parsed is not None and is_daily_free_cap(exc):
                    # The free-models-per-day cap is the key's whole daily allowance, shared by every free
                    # model on it: each one would fail the same way until the stated reset. Cool every free
                    # route for the reset (not one role's candidate for 8 h), so spontaneous admission skips rather
                    # than failing a wake on each model in turn.
                    off = min(parsed, MAX_QUOTA_COOL_OFF_S * 1000)
                    persisted, cool_error = 0.0, None
                    for sibling in self._daily_cap_siblings(cand):
                        span, err = self._cool_safe(sibling, now, off_ms=off, force=True, stated=True)
                        if sibling is cand:
                            persisted = span
                        cool_error = cool_error or err
                    row = {**attempt, "event": "fallback",
                           "reason": f"rate limited (daily free cap): {exc}", "scope": "account",
                           "cool_off_s": persisted}
                    if cool_error:
                        row["cool_error"] = cool_error
                    record(self.home, row, now_ms=now)
                    tried.add(key)
                    continue
                if parsed is not None:
                    # A provider-stated delay cools the candidate for every role sharing its key.
                    off = min(parsed, MAX_RETRY_AFTER_COOL_OFF_S * 1000)
                else:
                    off = self.rate_limit_cool_off_ms(self.role, key, wake=key_wake, shared=shared_free)
                # A free route has no account window: every role on the host uses the one provider
                # credential, so a marker-less 429 is evidence about that shared key, not about
                # this role's task. Cooling only the role lets the next role spawn an engine and
                # collect the same refusal while the key is still refusing (inkling-2-mini,
                # 2026-12-21: 114 429s across 13 roles, no yield from 12:00Z to 21:50Z).
                role_only = parsed is None and not shared_free
                persisted, cool_error = self._cool_safe(cand, now, role_only=role_only, off_ms=off,
                                                        stated=parsed is not None)
                row = {**attempt, "event": "fallback",
                       "reason": f"rate limited: {exc}", "scope": "role" if role_only else "account",
                       "cool_off_s": persisted}
                if cool_error:
                    row["cool_error"] = cool_error
                record(self.home, row, now_ms=now)
                tried.add(key)
                continue
            except EngineAuthDead as exc:
                # The CLI login itself cannot authenticate: every role fails the same way until a
                # human renews it. Block the candidate host-wide for a bounded window so each
                # wake does not re-select it (the safety net is otherwise never cooled).
                now = time.time() * 1000
                persisted, cool_error = self._cool_safe(cand, now, off_ms=AUTH_DEAD_COOL_OFF_S * 1000,
                                                        force=True)
                dead_window = ({} if persisted <= 0
                               else {"scope": "all", "cool_off_s": persisted})
                if cool_error:
                    dead_window["cool_error"] = cool_error
                record(self.home, {**attempt, "event": "fallback",
                                   "reason": f"login dead: {exc}", **dead_window}, now_ms=now)
                tried.add(key)
                continue
            except EngineRejected as exc:
                # The model refused before any tool call: no effect, so fall through now, and cool this
                # candidate so the next wake does not pick it first again. The row states the
                # scope and window actually persisted so the cool-off detector can see it;
                # the safety net is never cooled and makes no such claim.
                now = time.time() * 1000
                persisted, cool_error = self._cool_safe(cand, now)
                refused_window = ({} if persisted <= 0
                                  else {"scope": "all", "cool_off_s": persisted})
                if cool_error:
                    refused_window["cool_error"] = cool_error
                record(self.home, {**attempt, "event": "fallback",
                                   "reason": f"refused: {exc}", **refused_window}, now_ms=now)
                tried.add(key)
                continue
            except EngineNotStarted as exc:
                # The command never ran, so the wake has no effect: fall through to the next candidate now.
                # No cool-off: an unavailable binary is not evidence the account is exhausted.
                record(self.home, {**attempt, "event": "fallback",
                                   "reason": f"did not start: {exc}"}, now_ms=time.time() * 1000)
                tried.add(key)
                continue
            except EngineTimeout as exc:
                now = time.time() * 1000
                if key_wake and yielding.receipt_path(self.home, key_wake).exists():
                    # The wake already yielded before the engine was cut off: record it as yielded
                    # and clear the candidate's cooling instead of cooling a healthy candidate.
                    self._clear(key, started_ms)
                    record(self.home, {**attempt, "event": "outcome", "outcome": "yielded"}, now_ms=now)
                    self._observe(now)
                    return 0
                event = {**attempt, "event": "outcome", "outcome": "timeout", "reason": str(exc)}
                # The bound that ended the run is already known here; the work record keeps it,
                # but the ledger is what the waste and ceiling checks read. Re-deriving it from
                # the free-text reason loses it (a 2026-12-14 mining of 359 timeout rows found
                # none carried a cut while the work records named hard_cap/stall/first_output).
                if getattr(exc, "cut", None):
                    event["cut"] = exc.cut
                _lat = getattr(engine, "first_output_s", None)
                if _lat is not None:
                    event["first_output_s"] = _lat
                # The cut detail's memory/procs measurement belongs in the ledger too: the
                # work record carries it (wake.py), but the ledger is what mining and the
                # waste/ceiling checks read, and post-f98d0203f cuts (2026-12-15 11:36Z,
                # 14:25Z) arrived there with none of it. ``idle_s`` is copied for the same
                # reason: it is the only field that tells a hard cap hit while the engine was
                # still producing (idle_s 0) from one that had gone quiet (2026-12-15 17:41Z
                # genome: idle_s 24.8, jobs {}; the same day's 12-12 rust-plan cut: idle_s 0
                # with five jobs running). Copy only the numeric fields the cut recorded;
                # other detail (jobs, awaiting_*) stays in the work record.
                _detail = getattr(exc, "detail", None) or {}
                for _field in ("idle_s", "mem_mib", "mem_peak_mib", "mem_max_mib", "procs",
                               "startup_s", "session_s", "omp_log_first_s", "omp_log_last_s",
                               "startup_phase_s"):
                    if _field in _detail:
                        event[_field] = _detail[_field]
                # A first-output cut is effect-free by construction: no provider event
                # means no toolcall ever started, so this wake can fall through to the
                # next candidate now instead of dying and waiting for a fresh wake.
                # Provider stalls cluster by account (2026-12-15 03:31Z: seven roles cut
                # within seconds), so the fallthrough only helps across accounts; the
                # tried set + global cool-off keep it from retrying the stalled account.
                # Any other cut may have acted, so it still re-raises after cooling.
                silent_first = getattr(exc, "cut", None) == "first_output"
                local_startup = silent_first and first_output_local_startup(_detail)
                try:
                    if local_startup:
                        event.update(scope="none", cool_off_s=0.0, local_startup=True)
                    else:
                        global_cut = getattr(exc, "cut", None) in ("stall", "first_output")
                        try:
                            off, repeats = self._cool_after_failure(cand, now, timed_out=True, silent=global_cut)
                        except OSError as exc:
                            # A state-write or lock failure must not crash the wake or hide its effect:
                            # degrade to no persisted cool-off (cool_off_s 0) and record the evidence,
                            # mirroring the _cool_safe fallback path fixed in c4b40e935 / 572a2734e.
                            off, repeats = 0.0, 1
                            event["cool_error"] = f"{type(exc).__name__}: {exc}"[:200]
                        event.update(scope="all" if repeats >= 2 or global_cut else "role", repeats=repeats, cool_off_s=off / 1000)
                finally:
                    # The wake-waste detector needs the outcome even if routing state cannot be updated.
                    record(self.home, event, now_ms=now)
                self._observe(now)
                if silent_first:
                    tried.add(key)
                    continue
                raise
            except Exception as exc:
                # A provider error that is not one of the typed engine failures (e.g. a raw HTTP
                # 404/500 from the model provider) must not crash the wake without a yield. Treat it
                # like a refusal: no confirmed effect, cool the candidate, fall through to the next
                # candidate now instead of letting the wake die with exit 3 and no yield.
                now = time.time() * 1000
                # _cool cools the candidate for every role (role_only=False), so the row claims the
                # same all-role scope as a refusal; the safety net is never cooled and claims none.
                persisted, cool_error = self._cool_safe(cand, now)
                refused_window = ({} if persisted <= 0
                                  else {"scope": "all", "cool_off_s": persisted})
                if cool_error:
                    refused_window["cool_error"] = cool_error
                record(self.home, {**attempt, "event": "fallback",
                                   "reason": f"provider error: {exc}", **refused_window}, now_ms=now)
                tried.add(key)
                continue
            yielded = bool(key_wake) and yielding.receipt_path(self.home, key_wake).exists()
            # Quota spent after the run acted: the effect is unknown (no yield), so the wake stays unknown and does
            # not fall through, but the account is out for every role until its window resets.
            spent = None if yielded else (engine.spent_quota() if hasattr(engine, "spent_quota") else None)
            # A 429 after the run acted is the same account-wide news: omp's free provider states how long it
            # will keep refusing (docs and health 2026-12-15 16:53Z/16:58Z: retry-after-ms=25595000), and the
            # ordinary no-yield cool of 30 min let every other role select the refused account again.
            limited = None if (yielded or spent) else (
                engine.rate_limited_after_effect() if hasattr(engine, "rate_limited_after_effect") else None)
            stated_ms = retry_after_ms(limited) if limited else None
            outcome = "yielded" if yielded else f"no yield (exit {code})"
            if spent:
                outcome += ", quota spent after acting"
            elif limited:
                outcome += ", rate limited after acting"
            # The outcome row records the cool-off actually written, so a candidate that is picked again
            # soon after can be checked against what was persisted (a 2026-11-28 senses wake was re-routed
            # to the same no-yield candidate 40 s after its cool-off, and the state held no entry for it).
            cooled: dict = {}
            refusal = spent or limited
            if yielded:
                self._clear(key, started_ms)
            elif spent:
                now = time.time() * 1000
                off = self.quota_cool_off_ms(engine, now)
                persisted, cool_error = self._cool_safe(cand, now, off_ms=off,
                                                        force=_is_safety_net(cand))
                cooled = {"cool_off_s": persisted, "cooled_key": key}
                if cool_error:
                    cooled["cool_error"] = cool_error
            elif stated_ms is not None:
                now = time.time() * 1000
                off = min(stated_ms, MAX_RETRY_AFTER_COOL_OFF_S * 1000)
                persisted, cool_error = self._cool_safe(cand, now, off_ms=off)
                # Only what was persisted: the safety net is never cooled by a rate limit.
                cooled = {} if _is_safety_net(cand) else {"cool_off_s": persisted, "cooled_key": key}
                if cool_error:
                    cooled["cool_error"] = cool_error
            else:
                now = time.time() * 1000
                cool_error = None
                try:
                    off, repeats = self._cool_after_failure(cand, now, timed_out=False)
                except OSError as exc:
                    # A state-write or lock failure must not hide the wake's effect:
                    # degrade to no persisted cool-off (cool_off_s 0) and record the evidence,
                    # mirroring the _cool_safe fallback path fixed in c4b40e935 / 572a2734e.
                    off, repeats = 0.0, 1
                    cool_error = f"{type(exc).__name__}: {exc}"[:200]
                cooled = {"cool_off_s": off / 1000, "repeats": repeats, "scope": "all",
                          **({"cooled_key": key} if off else {})}
                if cool_error:
                    cooled["cool_error"] = cool_error
            _lat = getattr(engine, "first_output_s", None)
            if _lat is not None:
                cooled["first_output_s"] = _lat
            record(self.home, {**attempt, "event": "outcome",
                               "outcome": outcome, **({"scope": "account", "reason": refusal} if refusal else {}),
                               **cooled},
                   now_ms=time.time() * 1000)
            self._observe(time.time() * 1000)
            return code


def for_role(home, role: str):
    """A RoutedEngine for a role listed in the site routes file, else None (legacy engine file applies)."""
    routes = load_routes(home)
    if routes is None or role not in routes["roles"]:
        return None
    return RoutedEngine(home, role, routes)


def cmd_publish(args) -> int:
    result = publish(args.home)
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else f"engine-routing {result['state']}: {result['reason']}")
    return {"GREEN": 0, "RED": 2}.get(result["state"], 3)     # the producer check contract: 2 RED, 3 cannot tell


def cmd_choose(args) -> int:
    engine = for_role(args.home, args.role)
    if engine is None:
        print(f"no routes for {args.role}")
        return 3
    choice = engine.admission()
    print(json.dumps(choice, indent=2, sort_keys=True))
    return 0 if choice["decision"] == "select" else 3


def cmd_cooling(args) -> int:
    routes = load_routes(args.home)
    cool = routes["cool_off_s"] if routes else DEFAULT_COOL_OFF_S
    rows = cooling_table(_load_state(args.home)["cooling"], time.time() * 1000, cool)
    for r in rows:
        print(f"{r['role']:<10} {r['candidate']}  age {r['age_s']}s  left {r['left_s']}s")
    if not rows:
        print("nothing cooling")
    return 0


def cmd_running(args) -> int:
    routes = load_routes(args.home)
    now_ms = time.time() * 1000
    horizon = routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S) if routes else DEFAULT_HARD_TIMEOUT_S
    counts = running_candidates(args.home, now_ms=now_ms, horizon_s=horizon)
    caps = {}
    if routes:
        for cands in routes["roles"].values():
            for c in cands:
                if c.get("max_parallel") is not None:
                    caps[candidate_key(c)] = c["max_parallel"]
    for key in sorted(counts):
        cap = caps.get(key)
        print(f"{key}  running {counts[key]}" + (f" of {cap}" if cap else ""))
    if not counts:
        print("no candidate is running")
    return 0


def cmd_unexplained(args) -> int:
    routes = load_routes(args.home)
    now_ms = time.time() * 1000
    horizon = routes.get("hard_timeout_s", DEFAULT_HARD_TIMEOUT_S) if routes else DEFAULT_HARD_TIMEOUT_S
    rows = unexplained_opens(args.home, now_ms=now_ms, horizon_s=horizon)
    for at, role, key, wake in rows:
        age = int((now_ms - at) / 1000)
        print(f"{_iso(at)}  {age:>7}s ago  {str(role):<10} {key}  {wake}")
    if not rows:
        print("no open select is both expired and unexplained")
    return 0


def cmd_ledger(args) -> int:
    path = _dir(args.home) / LEDGER
    lines = file_lines(path) if path.is_file() else []
    for line in lines[-args.lines:]:
        print(line)
    return 0


def register(sub) -> None:
    router = sub.add_parser("router", help="Inner engine router: per-role candidates, cool-offs, ledger").add_subparsers(
        dest="router_command", required=True)
    p = router.add_parser("publish", help="Recompute and observe the engine-routing signal")
    p.add_argument("--json", action="store_true"); p.set_defaults(func=cmd_publish)
    p = router.add_parser("choose", help="Dry-run the choice for a role (no ledger, no cool-off change)")
    p.add_argument("role"); p.set_defaults(func=cmd_choose)
    p = router.add_parser("cooling", help="Cooled (role, candidate) pairs with age"); p.set_defaults(func=cmd_cooling)
    p = router.add_parser("running", help="Candidates with a wake still running, against their parallelism cap")
    p.set_defaults(func=cmd_running)
    p = router.add_parser("unexplained", help="Expired open selects whose wake never wrote a closing row")
    p.set_defaults(func=cmd_unexplained)
    p = router.add_parser("ledger", help="Last routing events")
    p.add_argument("--lines", type=int, default=40); p.set_defaults(func=cmd_ledger)

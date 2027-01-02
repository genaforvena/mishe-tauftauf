"""The RouterAI balance admission must re-age the balance observation, not trust the producer's FRESH label.

status_from_payload re-ages every account window against `now` (its docstring: "admission never trusts
a FRESH label the producer wrote earlier"), but the routerai balance row is passed through on its
state label alone. The producer writes observed_at = its own read time each run, so today the file-level
produced_at gate (MAX_AGE_S) is what keeps a stale balance out; the row-level check is missing.

The strict xfail below records that gap. It is not fixed here: admission is dispatch-path code, and a
dispatch change keeps separate fresh review. Remove the xfail marker with the fix.
"""
import json

import pytest

from mishe_tauftauf import budget_producer as bp
from mishe_tauftauf import engine_router as er


def _payload(now, observed_at, balance=5.0):
    return {
        "schema": bp.SCHEMA,
        "produced_at": now,
        "accounts": {},
        "routerai": {"llm": {"state": "FRESH", "balance": balance, "observed_at": observed_at}},
    }


def test_fresh_balance_is_admitted():
    now = 1_800_000_000.0
    status = er.status_from_payload(_payload(now, now - 10), now=now)
    assert status["routerai_balance"] == 5.0


@pytest.mark.xfail(strict=True, reason="routerai balance row is not re-aged against now (engine_router.status_from_payload)")
def test_balance_older_than_window_is_not_admitted():
    now = 1_800_000_000.0
    status = er.status_from_payload(_payload(now, now - 3 * bp.MAX_AGE_S), now=now)
    assert "routerai_balance" not in status


@pytest.mark.xfail(strict=True, reason="routerai balance row is not re-aged against now (engine_router.status_from_payload)")
def test_old_balance_refused_by_eligibility():
    now = 1_800_000_000.0
    status = er.status_from_payload(_payload(now, now - 3 * bp.MAX_AGE_S), now=now)
    cand = {"engine": "routerai", "free": False, "account": None, "model": "routerai/some-model"}
    ok, _reason = er._eligible("writer", cand, status, now * 1000)
    assert ok is False


def test_missing_producer_timestamp_refuses_the_payload(tmp_path):
    home = tmp_path / "site"
    (home / "engine").mkdir(parents=True)
    payload = _payload(1_800_000_000.0, 1_800_000_000.0)
    del payload["produced_at"]
    (home / "engine" / "budget.json").write_text(json.dumps(payload), encoding="utf-8")
    assert er.live_status(home) is None

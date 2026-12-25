"""The Claude CLI's refusal document: what it says, and whether anything ran.

The fixture is the recorded refusal of 2026-11-17: a first-party weekly limit spent,
which ended every wake that picked the safety net without falling through.
"""
import json

import pytest

from mishe_tauftauf import claude_error_text as text

REFUSED = {
    "duration_api_ms": 0,
    "stop_reason": "stop_sequence",
    "total_cost_usd": 0,
    "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
              "cache_creation_input_tokens": 0},
    "modelUsage": {},
    "terminal_reason": "api_error",
    "is_error": True,
    "num_turns": 1,
    "subtype": "success",
    "api_error_status": 429,
    "api_error_origin": "first_party",
    "api_error": "usage_limit_reached",
    "result": "You've hit your weekly limit · resets Nov 18, 3am (UTC)",
    "type": "result",
    "duration_ms": 898,
}

ANSWERED = {
    "duration_api_ms": 12148,
    "is_error": False,
    "num_turns": 3,
    "usage": {"input_tokens": 6, "output_tokens": 2070, "cache_read_input_tokens": 66213,
              "cache_creation_input_tokens": 17622},
    "result": "done",
    "type": "result",
}


def write(tmp_path, document, name="prompt.out.json"):
    path = tmp_path / name
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_a_spent_weekly_limit_is_a_quota_error(tmp_path):
    document = text.load(write(tmp_path, REFUSED))
    refusal = text.refusal(document)
    assert text.is_quota_error(refusal)
    assert not text.is_rate_limit_error(refusal)
    assert "usage_limit_reached" in refusal


def test_a_refusal_that_ran_nothing_is_not_an_effect(tmp_path):
    document = text.load(write(tmp_path, REFUSED))
    assert text.inferred(document) is False
    assert text.refusal(document) is not None


def test_an_answered_run_is_an_effect_even_when_it_carries_a_refusal(tmp_path):
    answered = dict(ANSWERED, is_error=True, api_error="usage_limit_reached",
                    result="You've hit your weekly limit")
    assert text.inferred(text.load(write(tmp_path, answered))) is True


def test_a_successful_run_is_not_a_refusal(tmp_path):
    document = text.load(write(tmp_path, ANSWERED))
    assert text.refusal(document) is None
    assert text.inferred(document) is True


def test_the_stated_reset_is_read_as_utc(tmp_path):
    # 2026-11-17T00:00:00Z, and the provider named "Nov 18, 3am (UTC)".
    when = text.reset_at(text.load(write(tmp_path, REFUSED)), now=1794873600.0)
    assert when == 1794970800.0   # 2026-11-18T03:00:00Z


def test_time_only_reset_uses_the_next_utc_occurrence(tmp_path):
    # Claude's newer quota message omits the date: "5-hour limit · resets 4:50pm (UTC)".
    document = {"result": "You've hit your 5-hour limit · resets 4:50pm (UTC)"}
    now = 1796486400.0  # 2026-12-05T16:00:00Z
    assert text.reset_at(document, now=now) == 1796489400.0  # 16:50Z


def test_time_only_reset_already_passed_moves_to_tomorrow():
    document = {"result": "You've hit your 5-hour limit · resets 4:50pm (UTC)"}
    now = 1796490000.0  # 2026-12-05T17:00:00Z
    assert text.reset_at(document, now=now) == 1796575800.0  # 2026-12-06T16:50Z


def test_time_only_weekly_reset_is_unknown_instead_of_assuming_tomorrow():
    document = {"result": "You've hit your weekly limit · resets 4:50pm (UTC)"}
    now = 1796486400.0  # 2026-12-05T16:00:00Z
    assert text.reset_at(document, now=now) is None


def test_a_reset_already_past_moves_to_the_next_year(tmp_path):
    when = text.reset_at(text.load(write(tmp_path, REFUSED)), now=1794960000.0)
    assert when is not None and when > 1794960000.0


def test_codex_year_dated_reset_is_read_exactly():
    # The ChatGPT-account refusal, measured 2026-12-23 on the pub and senses streams.
    document = {"result": "You\u2019ve hit your usage limit. Upgrade to Plus to continue using Codex "
                           "(https://chatgpt.com/explore/plus), or try again at Dec 24th, 2026 6:22 PM."}
    now = 1798050800.0  # 2026-12-23T18:33:20Z
    assert text.reset_at(document, now=now) == 1798136520.0  # 2026-12-24T18:22:00Z


def test_codex_year_dated_reset_already_past_is_stale_not_tomorrow():
    document = {"result": "or try again at Dec 20th, 2026 6:22 PM."}
    now = 1798050800.0  # 2026-12-23T18:33:20Z
    assert text.reset_at(document, now=now) is None


def test_a_combined_refusal_returns_the_earliest_provider_reset():
    # Measured 2026-12-24 on two inconclusive records (59574319fd18, a7fb89f29a3a):
    # the reviewer tried Claude (5-hour limit, "resets 1:10am (UTC)") then fell back
    # to Codex ("try again at Jan 17th, 2027 3:08 PM"). The ladder tries Claude first,
    # so the 5-hour window is the next chance to succeed; returning only the
    # year-dated Codex line read as a 2027-01-17 wait.
    document = {"result": "RuntimeError: patch reader failed: stdout tail \"You've hit your "
                          "5-hour limit · resets 1:10am (UTC)\"; codex fallback unknown: Codex "
                          "CLI failed with exit 1: {\"error\":{\"message\":\"You've hit your usage "
                          "limit ... or try again at Jan 17th, 2027 3:08 PM.\"}}"}
    now = 1797644287.4459395  # 2026-12-19T01:38:07Z, the record's reviewed_at (past 01:10Z)
    assert text.reset_at(document, now=now) == 1797729000.0  # 2026-12-20T01:10:00Z
    assert text.reset_at(document, now=1797637800.0) == 1797642600.0  # 2026-12-18T23:50Z -> same day 01:10Z


def test_a_combined_refusal_takes_the_earlier_dated_reset_too():
    document = {"result": "You've hit your weekly limit · resets Dec 16, 3am (UTC); "
                          "or try again at Dec 14th, 2026 6:00 PM."}
    now = 1797033600.0  # 2026-12-12T00:00:00Z
    assert text.reset_at(document, now=now) == 1797271200.0  # 2026-12-14T18:00:00Z


def test_a_stale_dated_reset_more_than_a_year_past_is_unknown(tmp_path):
    # Measured 2026-12-16: refusals recorded after the named "resets Dec 16,
    # 3am (UTC)" window had closed were read as Dec 16 next year, arming 76
    # pending reviews for 2027-12-16. A reset a year out is stale text.
    stale = dict(REFUSED, result="You've hit your weekly limit · resets Nov 18, 3am (UTC)")
    now = 1795000000.0  # 2026-11-18 11:06:40Z, past the named 03:00 reset
    assert text.reset_at(stale, now=now) is None


def test_a_reset_in_the_past_without_a_stamp_is_unknown(tmp_path):
    assert text.reset_at(text.load(write(tmp_path, ANSWERED)), now=1794873600.0) is None


def test_a_malformed_document_yields_no_refusal(tmp_path):
    path = tmp_path / "prompt.out.json"
    path.write_text("{not json", encoding="utf-8")
    assert text.load(path) is None
    assert text.refusal(text.load(path)) is None
    assert text.load(tmp_path / "missing.out.json") is None


def test_a_dead_login_is_not_a_quota_or_rate_limit_refusal():
    dead = ("Failed to authenticate: this login reached its time limit and cannot be renewed. "
            "Run `claude auth login` to sign in again")
    assert text.is_dead_login(dead)
    assert not text.is_dead_login("You've hit your weekly limit · resets Dec 4, 3am (UTC)")
    assert not text.is_dead_login("rate_limit_error: too many requests")
    assert not text.is_dead_login("model refused before any tool call")
    assert not text.is_dead_login(None)


def test_a_rate_limit_is_not_a_quota_exhaustion():
    assert text.is_rate_limit_error("rate_limit_error: too many requests")
    assert not text.is_quota_error("rate_limit_error: too many requests")
    assert not text.is_quota_error(None)
    assert not text.is_rate_limit_error(None)


def test_a_payment_refusal_is_a_dead_lane_not_a_spent_quota():
    # The provider words an unpaid account more than one way, and each of them leaves the
    # same request unable to succeed until a human pays: those belong to the payment lane
    # the review ladder fences off, not the quota lane it retries on (measured 2026-12-01:
    # 11 of 35 unreviewed releases carried "payment is past due" and kept arming 3600s
    # rungs for it; the other wordings would have done the same).
    assert text.is_payment_error("patch reader failed: Claude Code can't use your Claude "
                                 "subscription, usually because a payment is past due · Pay or "
                                 "renew at https://claude.ai/settings/billing")
    assert text.is_payment_error("Your credit balance is too low to access the API")
    assert text.is_payment_error('{"api_error": "insufficient_balance"}')
    assert not text.is_payment_error(None)
    assert not text.is_payment_error("")
    # A spent weekly window is a slow lane: it recovers on its own, so the ladder must still
    # retry it rather than fence the record off.
    assert not text.is_payment_error("You've hit your weekly limit · resets Dec 4, 3am (UTC)")
    assert text.is_quota_error("You've hit your weekly limit · resets Dec 4, 3am (UTC)")

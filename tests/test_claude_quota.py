import json
from datetime import datetime, timezone

import pytest


NOW = datetime(2026, 11, 6, 14, 0, tzinfo=timezone.utc).timestamp()


def report():
    return dict(type="result", subtype="success", is_error=False, local_command="usage",
                duration_api_ms=0, num_turns=0, total_cost_usd=0, modelUsage={},
                usage=dict(input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0),
                result="You are currently using your subscription to power your Claude Code usage\n"
                       "Current session: 20% used · resets Nov 6, 4:30pm (UTC)\n"
                       "Current week (all models): 43% used · resets Nov 11, 3am (UTC)\n")


def test_native_usage_without_inference():
    from mishe_tauftauf.claude_quota_text import read_usage
    row = read_usage(json.dumps(report()), now=NOW)
    assert row["five_hour"]["used_percentage"] == 20
    assert row["seven_day"]["resets_at"] == datetime(2026, 11, 11, 3, tzinfo=timezone.utc).timestamp()
    assert row["source"] == "claude-native-usage"
    assert row["reset_precision_seconds"] == 60


def test_elapsed_time_and_day_annotations_are_accepted():
    # Exact native text observed 2026-12-08T15:07Z, which the strict regex rejected.
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report()
    r["result"] = ("You are currently using your subscription to power your Claude Code usage\n\n"
                   "Current session: 5% used · 7m of 5h · resets Nov 6, 8pm (UTC)\n"
                   "Current week (all models): 87% used · day 7 of 7 · resets Nov 11, 3am (UTC)\n")
    now = datetime(2026, 11, 6, 15, 30, tzinfo=timezone.utc).timestamp()  # 4h30m before the 8pm reset
    row = read_usage(json.dumps(r), now=now)
    assert row["state"] == "FRESH"
    assert row["five_hour"]["used_percentage"] == 5
    assert row["seven_day"]["used_percentage"] == 87


def test_week_reset_with_explicit_year_is_accepted():
    # Exact native text observed 2026-12-31T09:30Z, which the strict regex rejected.
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report()
    r["result"] = ("You are currently using your subscription to power your Claude Code usage\n\n"
                   "Current session: 8% used · 1h 25m of 5h · resets Dec 31, 1pm (UTC)\n"
                   "Current week (all models): 1% used · day 2 of 7 · resets Jan 6, 2027, 3am (UTC)\n")
    now = datetime(2026, 12, 31, 9, 30, tzinfo=timezone.utc).timestamp()
    row = read_usage(json.dumps(r), now=now)
    assert row["state"] == "FRESH"
    assert row["five_hour"]["used_percentage"] == 8
    assert row["seven_day"]["used_percentage"] == 1
    assert row["seven_day"]["resets_at"] == datetime(2027, 1, 6, 3, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("session", ["1h of 5h", "1h 7m of 5h", "59m of 5h"])
def test_session_elapsed_without_minutes_is_accepted(session):
    # Exact native line observed 2026-12-11T01:17Z ("1h of 5h"), which the regex rejected:
    # the producer then published budget-claude UNKNOWN for the whole hour.
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report()
    r["result"] = ("You are currently using your subscription to power your Claude Code usage\n\n"
                   f"Current session: 48% used · {session} · resets Nov 6, 4:30pm (UTC)\n"
                   "Current week (all models): 87% used · day 2 of 7 · resets Nov 11, 3am (UTC)\n")
    row = read_usage(json.dumps(r), now=NOW)
    assert row["state"] == "FRESH"
    assert row["five_hour"]["used_percentage"] == 48


@pytest.mark.parametrize("change", [dict(local_command="other"), dict(num_turns=1),
    dict(duration_api_ms=1), dict(modelUsage={"haiku": {}}), dict(total_cost_usd=.01),
    dict(is_error=True), dict(usage={}), dict(usage=dict(input_tokens=1)),
    dict(result="Current session: 20% used · resets Nov 6, 4:30pm (UTC)")])
def test_non_native_or_incomplete_report_is_rejected(change):
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report(); r.update(change)
    with pytest.raises(ValueError): read_usage(json.dumps(r), now=NOW)


@pytest.mark.parametrize("old,new", [("20%", "101%"), ("4:30pm", "1pm"),
    ("Nov 11", "Nov 30"), ("(UTC)", "(PST)"), ("20%", "NaN%")])
def test_invalid_percent_reset_or_timezone_is_rejected(old, new):
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report(); r["result"] = r["result"].replace(old, new)
    with pytest.raises(ValueError): read_usage(json.dumps(r), now=NOW)


def test_duplicate_window_is_rejected():
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report(); r["result"] += r["result"].splitlines()[1] + "\n"
    with pytest.raises(ValueError): read_usage(json.dumps(r), now=NOW)


def test_year_rollover():
    from mishe_tauftauf.claude_quota_text import read_usage
    now = datetime(2026, 12, 31, 23, tzinfo=timezone.utc).timestamp()
    r = report(); r["result"] = r["result"].replace("Nov 6, 4:30pm", "Jan 1, 1am").replace("Nov 11, 3am", "Jan 4, 3am")
    assert read_usage(json.dumps(r), now=now)["five_hour"]["resets_at"] == datetime(2027, 1, 1, 1, tzinfo=timezone.utc).timestamp()


def test_failure_preserves_raw_and_last_good_and_never_refreshes_windows(tmp_path):
    from mishe_tauftauf.claude_quota import collect
    from mishe_tauftauf.state_files import read_json
    import subprocess
    def good(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, json.dumps(report()), "")
    assert collect(tmp_path, now=NOW, runner=good)["state"] == "FRESH"
    before = read_json(tmp_path / "operator/budget/claude-native-quota.json")
    def bad(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 1, "malformed-native-output", "failed")
    assert collect(tmp_path, now=NOW + 600, runner=bad)["state"] == "UNKNOWN"
    current = read_json(tmp_path / "operator/budget/claude-native-quota.json")
    assert "five_hour" not in current
    evidence = [read_json(p) for p in (tmp_path / "operator/budget/native-evidence").glob("*.json")]
    assert any(e.get("previous") == before and e.get("stdout") == "malformed-native-output" for e in evidence)


def test_timeout_is_unknown(tmp_path):
    from mishe_tauftauf.claude_quota import collect
    import subprocess
    def timeout(*args, **kwargs): raise subprocess.TimeoutExpired(args[0], 45, output=b"partial")
    assert collect(tmp_path, now=NOW, runner=timeout)["state"] == "UNKNOWN"


def test_burn_uses_native_samples_even_with_legacy_statusline_history(tmp_path):
    from subprocess import CompletedProcess
    from mishe_tauftauf.budget_producer import build_accounts, load_burn_history
    from mishe_tauftauf.claude_quota import collect

    budget = tmp_path / "operator" / "budget"
    budget.mkdir(parents=True)
    legacy = budget / "claude-rate-history.jsonl"
    reset = datetime(2026, 11, 11, 3, tzinfo=timezone.utc).timestamp()
    legacy_bytes = json.dumps({"at": NOW - 3600, "seven_day": [10, reset]}) + "\n"
    legacy.write_text(legacy_bytes)

    earlier = report()
    earlier["result"] = earlier["result"].replace("43%", "38%")
    collect(tmp_path, now=NOW - 1800,
            runner=lambda command, **_: CompletedProcess(command, 0, json.dumps(earlier), ""))
    current = collect(tmp_path, now=NOW,
                      runner=lambda command, **_: CompletedProcess(command, 0, json.dumps(report()), ""))
    burn_history = load_burn_history(tmp_path, NOW)
    weekly = build_accounts(None, current, NOW, burn_history)["claude"]["windows"]["7d"]

    assert weekly["burn_source"] == "history"
    assert weekly["burn_h"] == pytest.approx(0.1)
    assert weekly["eta_s"] == pytest.approx(5.7 * 3600)
    assert legacy.read_text() == legacy_bytes


# Fixture: the /usage text captured at the 5 h reset instant, 02:20Z 2026-11-11
# (operator/budget/native-evidence/1794363599532186770-340232cf31e54e25bf0ce512b87f3c75.json).
RESET_INSTANT_NOW = 1794363599.5321822
RESET_INSTANT_TEXT = ("You are currently using your subscription to power your Claude Code usage\n\n"
                      "Current session: 0% used\n"
                      "Current week (all models): 99% used · resets Nov 11, 2:59am (UTC)\n"
                      "Current week (Fable): 0% used · resets Nov 11, 3am (UTC)\n\n"
                      "What's contributing to your usage?\n")


def reset_instant_report(text=RESET_INSTANT_TEXT):
    row = report()
    row["result"] = text
    return row


def test_reset_instant_without_session_reset_is_unknown_and_never_zero():
    from mishe_tauftauf.claude_quota_text import read_usage
    result = read_usage(json.dumps(reset_instant_report()), now=RESET_INSTANT_NOW)
    assert result["state"] == "UNKNOWN"
    assert "five_hour" not in result
    assert result["seven_day"]["used_percentage"] == 99
    assert result["seven_day"]["resets_at"] == datetime(2026, 11, 11, 2, 59, tzinfo=timezone.utc).timestamp()


def test_reset_instant_collect_is_unknown_and_writes_no_rate_history(tmp_path):
    from mishe_tauftauf.claude_quota import collect
    from mishe_tauftauf.claude_quota_text import CLAUDE_HISTORY
    import subprocess
    def runner(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, json.dumps(reset_instant_report()), "")
    assert collect(tmp_path, now=RESET_INSTANT_NOW, runner=runner)["state"] == "UNKNOWN"
    assert not (tmp_path / "operator" / "budget" / CLAUDE_HISTORY).exists()


def test_reset_instant_collect_probes_rate_limit_event_into_fresh(tmp_path):
    from mishe_tauftauf.claude_quota import collect
    from mishe_tauftauf.claude_quota_text import CLAUDE_HISTORY
    import subprocess
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        out = (stream(five_hour=dict(utilization=0.02, resetsAt=RESET_INSTANT_NOW + 3600),
                      seven_day=dict(utilization=0.5, resetsAt=RESET_INSTANT_NOW + 86400))
               if "stream-json" in command else json.dumps(reset_instant_report()))
        return subprocess.CompletedProcess(command, 0, out, "")
    row = collect(tmp_path, now=RESET_INSTANT_NOW, runner=runner)
    assert row["state"] == "FRESH" and row["method"] == "rate_limit_event"
    assert row["five_hour"]["used_percentage"] == 2
    assert row["seven_day"]["used_percentage"] == 50
    assert len(calls) == 2 and "/usage" not in calls[1] and "claude-haiku-5-5" in calls[1]
    assert (tmp_path / "operator" / "budget" / CLAUDE_HISTORY).exists()


def test_session_without_reset_is_rejected_unless_zero_percent():
    from mishe_tauftauf.claude_quota_text import read_usage
    bad = RESET_INSTANT_TEXT.replace("Current session: 0% used", "Current session: 20% used")
    with pytest.raises(ValueError):
        read_usage(json.dumps(reset_instant_report(bad)), now=RESET_INSTANT_NOW)


def test_reset_at_precision_boundary_is_not_false_unknown():
    from mishe_tauftauf.claude_quota_text import read_usage
    # Native /usage at 2026-11-18 07:59:01Z rounded the live 5h reset down to
    # "7:59am" — one second before `now`. The strict lower bound discarded the
    # whole sample, including a healthy 7d window. Evidence is preserved at
    # operator/budget/native-evidence/1794988741330126579-42da3ed4....json.
    now = datetime(2026, 11, 18, 7, 59, 1, tzinfo=timezone.utc).timestamp()
    r = report()
    r["result"] = ("Current session: 100% used · resets Nov 18, 7:59am (UTC)\n"
                   "Current week (all models): 9% used · resets Nov 25, 2:59am (UTC)\n")
    row = read_usage(json.dumps(r), now=now)
    assert row["state"] == "FRESH"
    assert row["five_hour"]["resets_at"] == datetime(2026, 11, 18, 7, 59, tzinfo=timezone.utc).timestamp()
    assert row["seven_day"]["resets_at"] == datetime(2026, 11, 25, 2, 59, tzinfo=timezone.utc).timestamp()


def test_reset_beyond_precision_in_the_past_is_still_rejected():
    from mishe_tauftauf.claude_quota_text import read_usage
    # Keep the tolerance bounded: a display more than one precision unit stale
    # (61 s here) must stay UNKNOWN, never become a fresh-looking window.
    now = datetime(2026, 11, 18, 8, 0, 1, tzinfo=timezone.utc).timestamp()
    r = report()
    r["result"] = ("Current session: 100% used · resets Nov 18, 7:59am (UTC)\n"
                   "Current week (all models): 9% used · resets Nov 25, 2:59am (UTC)\n")
    with pytest.raises(ValueError):
        read_usage(json.dumps(r), now=now)


# Fixture: the /usage text captured at 2026-12-02T14:31Z, after the native report stopped
# carrying its window lines (operator/budget/native-evidence/1796221869396222578-….json).
# The activity panel it kept ("Last 7d · 2105 requests", "Top skills: …") is explicitly
# approximate and machine-local, so it is not a rate-limit window and must never be read as one.
NO_WINDOWS_TEXT = ("You are currently using your subscription to power your Claude Code usage\n"
                   "\nWhat's contributing to your usage?\n"
                   "Approximate · sessions on this machine only · shares overlap\n\n"
                   "Last 7d · 2105 requests · 11 sessions\n"
                   "  94%  Review sessions active over many hours\n")


def test_report_without_window_lines_is_rejected_with_its_shape_named():
    from mishe_tauftauf.claude_quota_text import read_usage
    r = report(); r["result"] = NO_WINDOWS_TEXT
    with pytest.raises(ValueError, match="no window lines"):
        read_usage(json.dumps(r), now=NOW)


def test_report_with_one_window_line_still_reports_both_required():
    from mishe_tauftauf.claude_quota_text import read_usage
    # A present-but-unusable window is a different failure from an absent report: it is rejected
    # where the line itself is malformed, never with the "no window lines" wording, which would
    # name the wrong cause upstream (a client that stopped reporting windows).
    r = report(); r["result"] = NO_WINDOWS_TEXT + "Current session: 3% used\n"
    with pytest.raises(ValueError, match="reset time missing"):
        read_usage(json.dumps(r), now=NOW)


def stream(**windows):
    base = dict(five_hour=dict(utilization=0.02, resetsAt=NOW + 3600),
                seven_day=dict(utilization=0.5, resetsAt=NOW + 86400))
    base.update(windows)
    return json.dumps(dict(type="system")) + "\n" + json.dumps(
        dict(type="rate_limit_event", rate_limit_info=dict(unifiedWindows=base))) + "\n"


def test_missing_window_lines_fall_back_to_rate_limit_event(tmp_path):
    from mishe_tauftauf.claude_quota import collect
    import subprocess
    bare = report(); bare["result"] = "You are currently using your subscription"
    calls = []
    def run(command, **kwargs):
        calls.append(command)
        out = stream() if "stream-json" in command else json.dumps(bare)
        return subprocess.CompletedProcess(command, 0, out, "")
    row = collect(tmp_path, now=NOW, runner=run)
    assert row["state"] == "FRESH" and row["method"] == "rate_limit_event"
    assert row["five_hour"]["used_percentage"] == 2 and row["seven_day"]["used_percentage"] == 50
    assert len(calls) == 2 and "/usage" not in calls[1] and "claude-haiku-5-5" in calls[1]


@pytest.mark.parametrize("raw", ["", "not json", stream(seven_day=None),
    stream(five_hour=dict(utilization=2, resetsAt=NOW + 60)),
    stream(five_hour=dict(utilization=0.1, resetsAt=NOW - 3600))])
def test_unusable_rate_limit_event_is_rejected(raw):
    from mishe_tauftauf.claude_quota_text import read_rate_limit_event
    with pytest.raises(ValueError): read_rate_limit_event(raw, now=NOW)

"""unit_last_exit reads the unit's latest exit even while a queued start is pending."""

from mishe_tauftauf import work_boundary


def test_queued_start_uses_journal_to_read_the_completed_exit(monkeypatch):
    # systemd clears the exit timestamp during activation; the unit journal is authoritative.
    values = {
        "ActiveState": "activating",
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": "",
        "InactiveEnterTimestamp": "Mon 2026-11-09 20:32:40 UTC",
    }
    monkeypatch.setattr(work_boundary, "_journal_last_exit", lambda unit: (1794256360.0, True))
    exited_at, clean = work_boundary.unit_last_exit("mishe-wake@genome.service", values)
    assert clean is True
    assert exited_at == 1794256360  # 2026-11-09T20:32:40Z


def test_activating_unit_uses_journal_instead_of_reset_success_fields(monkeypatch):
    # 2026-12-14: systemd kept the failed attempt's InactiveEnterTimestamp but reset
    # Result/ExecMainStatus for the currently activating retry, falsely clearing RED.
    values = {
        "Type": "oneshot",
        "ActiveState": "activating",
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": "",
        "InactiveEnterTimestamp": "Mon 2026-12-14 06:57:56 UTC",
    }
    failure = (1797231476.106822, False)
    monkeypatch.setattr(work_boundary, "_journal_last_exit", lambda unit: failure)
    assert work_boundary.unit_last_exit("mishe-wake@witness.service", values) == failure


def test_exit_timestamp_wins_when_present():
    values = {
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": "Mon 2026-11-09 20:31:53 UTC",
        "InactiveEnterTimestamp": "Mon 2026-11-09 20:32:40 UTC",
    }
    assert work_boundary.unit_last_exit("u", values) == (1794256313, True)


def test_failed_exit_is_not_clean():
    values = {
        "Result": "exit-code",
        "ExecMainStatus": "3",
        "ExecMainExitTimestamp": "",
        "InactiveEnterTimestamp": "Mon 2026-11-09 20:29:21 UTC",
    }
    _, clean = work_boundary.unit_last_exit("u", values)
    assert clean is False


def test_no_exit_time_reads_as_unknown(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("missing manager evidence cannot justify a journal fallback")

    monkeypatch.setattr(work_boundary.subprocess, "run", unexpected)
    assert work_boundary.unit_last_exit("u", {}) is None


def test_condition_skipped_run_is_not_a_clean_exit():
    # The live shape on 2026-12-11: the host guard's marker skips the unit; systemd still reports success/0.
    values = {
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": "Fri 2026-12-11 09:23:00 UTC",
        "ConditionResult": "no",
    }
    exited_at, clean = work_boundary.unit_last_exit("mishe-producer-network-endpoint-rtt.service", values)
    assert clean is False
    assert exited_at is not None


def test_condition_met_clean_exit_still_counts():
    values = {
        "Result": "success",
        "ExecMainStatus": "0",
        "ExecMainExitTimestamp": "Fri 2026-12-11 09:23:00 UTC",
        "ConditionResult": "yes",
    }
    assert work_boundary.unit_last_exit("u", values)[1] is True

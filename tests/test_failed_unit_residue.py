"""Tests for checks/failed-unit-residue.py: failed manager units older than the bound are RED."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "failed-unit-residue.py"


@pytest.fixture(scope="module")
def check():
    spec = importlib.util.spec_from_file_location("failed_unit_residue", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PROPERTIES = ("InactiveEnterTimestampMonotonic", "Transient", "Result", "Environment")


def fake_run(listing: str, stamps: dict[str, str], returncode: int = 0, journal: str | None = "",
             transient: set[str] | None = None, sites: dict[str, str] | None = None,
             results: dict[str, str] | None = None, calls: list[list[str]] | None = None,
             system_listing: str | None = None, system_journal: str | None = "",
             no_entries: bool = False):
    """A run stub: unit listing, per-unit properties, and the journal text (None = unreadable).

    ``listing`` is the user-scope listing unless ``system_listing`` is given (then
    ``listing`` names the system-scope units and ``system_listing`` the user-scope
    ones); ``system_journal`` defaults to ``journal``. The scope is read from the
    ``--user`` flag, as systemctl would.
    """
    transient = transient or set()
    sites = sites or {}
    results = results or {}
    if system_listing is None:
        system_listing, user_listing = "", listing
    else:
        system_listing, user_listing = listing, system_listing
    if system_journal == "":
        system_journal = journal
    def run(args):
        if calls is not None:
            calls.append(args)
        if "list-units" in args:
            text = user_listing if "--user" in args else system_listing
            return subprocess.CompletedProcess(args, returncode, stdout=text, stderr="")
        if args[0] == "journalctl":
            text = journal if "--user" in args else system_journal
            if text is None:
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="denied")
            if no_entries:
                return subprocess.CompletedProcess(args, 1, stdout="-- No entries --\n", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout=text, stderr="")
        # Batched `show` (and the one-unit form): operands are the args after
        # "show" up to the first "-p"; blocks are blank-line separated, operand order.
        operands = []
        seen_show = False
        for arg in args:
            if arg == "show":
                seen_show = True
                continue
            if not seen_show:
                continue
            if arg == "-p":
                break
            operands.append(arg)
        blocks = []
        for unit in operands:
            lines = []
            for prop in (arg for arg in args if arg in PROPERTIES):
                if prop == "Transient":
                    value = "yes" if unit in transient else "no"
                elif prop == "Environment":
                    site = sites.get(unit)
                    value = f"MISHE_SEED_HOME={site}" if site else ""
                elif prop == "Result":
                    value = results.get(unit, "exit-code")
                else:
                    value = stamps.get(unit, "")
                lines.append(f"{prop}={value}")
            blocks.append("\n".join(lines))
        return subprocess.CompletedProcess(args, 0, stdout="\n\n".join(blocks) + "\n", stderr="")
    return run


def test_old_residue_is_red_and_names_the_unit(check):
    listing = "mishe-failed@mishe-producer-x.service.service loaded failed failed Failure report\n"
    run = fake_run(listing, {"mishe-failed@mishe-producer-x.service.service": str(1000 * 1_000_000)})
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "mishe-failed@mishe-producer-x.service.service" in line
    assert "120 min" in line


def test_failed_reporter_older_than_five_minutes_is_red_early(check):
    # 2026-12-25: a reporter is triggered once and never retried, so a failed reporter is a
    # lost report at once; the hour bound hid it while the producer signal stayed GREEN.
    listing = "rtail-failed@rtail-producer-queue-low.service.service loaded failed failed Report\n"
    run = fake_run(listing,
                   {"rtail-failed@rtail-producer-queue-low.service.service": str(1000 * 1_000_000)},
                   results={"rtail-failed@rtail-producer-queue-low.service.service": "timeout"})
    code, line = check.sample(run, uptime=1000 + 600, max_age=3600)
    assert code == 2
    assert "failure-report unit(s) older than 5 min" in line
    assert "rtail-failed@rtail-producer-queue-low.service.service [user] 10 min (timeout)" in line
    assert "lost or timed out" in line


def test_failed_reporter_within_five_minutes_is_green(check):
    listing = "mishe-failed@mishe-producer-x.service.service loaded failed failed Report\n"
    run = fake_run(listing,
                   {"mishe-failed@mishe-producer-x.service.service": str(1000 * 1_000_000)},
                   results={"mishe-failed@mishe-producer-x.service.service": "timeout"})
    code, line = check.sample(run, uptime=1000 + 120, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_recent_failure_is_green(check):
    listing = "mishe-producer-y.service loaded failed failed Producer\n"
    run = fake_run(listing, {"mishe-producer-y.service": str(9000 * 1_000_000)})
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_no_failed_units_is_green(check):
    code, line = check.sample(fake_run("", {}), uptime=500.0, max_age=3600)
    assert code == 0
    assert "no failed manager unit" in line


def test_unreadable_systemctl_is_unknown_not_green(check):
    code, line = check.sample(fake_run("", {}, returncode=1), uptime=500.0, max_age=3600)
    assert code == 3
    assert line.startswith("UNKNOWN")


def test_missing_timestamp_is_unknown_not_green(check):
    listing = "mishe-producer-z.service loaded failed failed Producer\n"
    code, line = check.sample(fake_run(listing, {}), uptime=5000.0, max_age=3600)
    assert code == 3
    assert "mishe-producer-z.service" in line


def test_fresh_but_repeating_unit_is_red(check):
    # 2026-12-08: bssh-human-typed-relay.service failed every 5 min for days; each failure was
    # fresh at a sample, so the age test alone read GREEN and no signal named it.
    listing = "bssh-human-typed-relay.service loaded failed failed Relay\n"
    journal = ("1796750000 bssh-human-typed-relay.service: Failed with result 'exit-code'.\n"
               "1796750300 bssh-human-typed-relay.service: Failed with result 'exit-code'.\n"
               "1796750600 bssh-human-typed-relay.service: Failed with result 'exit-code'.\n"
               "1796750300 rtail-wake@rerun.service: Failed with result 'exit-code'.\n")
    run = fake_run(listing, {"bssh-human-typed-relay.service": str(9000 * 1_000_000)}, journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "bssh-human-typed-relay.service [user] x3 over 10 min" in line
    assert "rtail-wake@rerun.service" not in line      # not a failed unit here: never invented


def test_two_failures_a_window_apart_are_red_by_span(check):
    # A slower timer gives fewer than min_repeats lines in the window, but the span is direct
    # evidence the failure is continuous: the bssh relay at 49 runs a week sat exactly at 3.
    listing = "slow.service loaded failed failed Slow\n"
    journal = ("1796750000 slow.service: Failed with result 'exit-code'.\n"
               "1796750700 slow.service: Failed with result 'exit-code'.\n")
    run = fake_run(listing, {"slow.service": str(9000 * 1_000_000)}, journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "slow.service [user] x2 over 12 min" in line


def test_two_failures_seconds_apart_stay_green(check):
    # Retry noise inside one run is not a repeating failure: only the span separates them.
    listing = "noisy.service loaded failed failed Noisy\n"
    journal = ("1796750000 noisy.service: Failed with result 'exit-code'.\n"
               "1796750005 noisy.service: Failed with result 'exit-code'.\n")
    run = fake_run(listing, {"noisy.service": str(9000 * 1_000_000)}, journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")



def test_start_limit_repeat_says_the_work_never_started(check):
    """2026-12-13: dispatch's 60 s timer hit StartLimitBurst 3 (runs took ~73 s and succeeded);
    the repeat clause read like a failing run, not a timer outrunning its own work."""
    listing = "tgft-producer-dispatch.service loaded failed failed Dispatch\n"
    journal = ("1797140208 tgft-producer-dispatch.service: Failed with result 'start-limit-hit'.\n"
               "1797140271 tgft-producer-dispatch.service: Failed with result 'start-limit-hit'.\n"
               "1797140548 tgft-producer-dispatch.service: Failed with result 'start-limit-hit'.\n")
    run = fake_run(listing, {"tgft-producer-dispatch.service": str(9000 * 1_000_000)}, journal=journal,
                   results={"tgft-producer-dispatch.service": "start-limit-hit"})
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "start-limit-hit so the work never started: tgft-producer-dispatch.service" in line


def test_exit_code_repeat_carries_no_start_limit_clause(check):
    listing = "tgft-producer-host-capacity.service loaded failed failed Host capacity\n"
    journal = ("1797140208 tgft-producer-host-capacity.service: Failed with result 'exit-code'.\n"
               "1797140271 tgft-producer-host-capacity.service: Failed with result 'exit-code'.\n"
               "1797140548 tgft-producer-host-capacity.service: Failed with result 'exit-code'.\n")
    run = fake_run(listing, {"tgft-producer-host-capacity.service": str(9000 * 1_000_000)}, journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "start-limit-hit" not in line

def test_fresh_unit_without_repeats_is_green(check):
    listing = "plant-x.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-x.service": str(9000 * 1_000_000)},
                   journal="plant-x.service: Failed with result 'exit-code'.\n")
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_no_entries_journal_is_readable_empty_not_unknown(check):
    # journalctl --grep exits 1 with "-- No entries --" on a quiet 15-min window
    # (live 2026-12-21 after probe residue was cleaned); a fresh transient unit is
    # GREEN, not UNKNOWN, when that empty answer is the only journal evidence.
    listing = "row37-score.service loaded failed failed One-shot run\n"
    run = fake_run(listing, {"row37-score.service": str(1000 * 1_000_000)},
                   transient={"row37-score.service"}, no_entries=True)
    code, line = check.sample(run, uptime=1000 + 5400, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_unreadable_journal_on_fresh_unit_is_unknown_not_green(check):
    # A repeating failure cannot be ruled out when the journal cannot be read.
    listing = "plant-x.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-x.service": str(9000 * 1_000_000)}, journal=None)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 3
    assert "plant-x.service" in line


def test_old_unit_is_red_without_reading_the_journal(check):
    listing = "plant-y.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-y.service": str(1000 * 1_000_000)}, journal=None)
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "plant-y.service [user] 120 min" in line


def test_unreadable_uptime_is_unknown(check):
    code, line = check.sample(fake_run("", {}), uptime=None, max_age=3600)
    assert code == 3
    assert line.startswith("UNKNOWN")


def test_failed_transient_unit_within_its_longer_bound_is_green(check):
    """A one-shot run's failed entry is diagnostic state: 90 min is not residue for it."""
    listing = "row37-score.service loaded failed failed One-shot run\n"
    run = fake_run(listing, {"row37-score.service": str(1000 * 1_000_000)},
                   transient={"row37-score.service"})
    code, line = check.sample(run, uptime=1000 + 5400, max_age=3600)
    assert code == 0
    assert line.startswith("GREEN")


def test_failed_transient_unit_past_its_longer_bound_is_red(check):
    listing = "row37-score.service loaded failed failed One-shot run\n"
    run = fake_run(listing, {"row37-score.service": str(1000 * 1_000_000)},
                   transient={"row37-score.service"})
    code, line = check.sample(run, uptime=1000 + 7 * 3600, max_age=3600)
    assert code == 2
    assert "row37-score.service" in line


def test_durable_unit_keeps_the_short_bound(check):
    """The same age is RED for a durable unit: the transient bound is not a general relaxation."""
    listing = "plant-y.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-y.service": str(1000 * 1_000_000)})
    code, line = check.sample(run, uptime=1000 + 5400, max_age=3600)
    assert code == 2
    assert "plant-y.service [user] 90 min" in line


def test_real_short_unix_journal_line_names_its_unit(check):
    # journalctl -o short-unix emits "<stamp> <host> <ident>[<pid>]: <unit>: Failed with result ...";
    # the fixture above starts at the unit, so a parser that only reads the line's first field
    # passes there while naming nothing on a real journal (2026-12-13: the tgft repeating units were
    # listed only by count, never by name).
    listing = "tgft-doctor.service loaded failed failed Doctor\n"
    journal = ("1797132410.868926 mesh-home systemd[1107]: tgft-doctor.service: Failed with result 'exit-code'.\n"
               "1797132707.113117 mesh-home systemd[1107]: tgft-doctor.service: Failed with result 'exit-code'.\n"
               "1797133007.552265 mesh-home systemd[1107]: tgft-doctor.service: Failed with result 'exit-code'.\n")
    # The unit itself is fresh (60 s since it failed): only the journal repeats can make it RED,
    # so a parser that names the wrong token yields GREEN and fails this test.
    run = fake_run(listing, {"tgft-doctor.service": str(9000 * 1_000_000)}, journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "tgft-doctor.service [user] x3 over 10 min" in line


def test_failed_units_are_named_with_their_site(check):
    # 2026-12-13: one user manager hosts several sites; all 17 failed units here were other
    # sites' and the RED line named none of them, so a reader could not tell whose failure it was.
    listing = ("tgft-producer-x.service loaded failed failed Producer\n"
               "rtail-wake@operator.service loaded failed failed Wake operator\n")
    stamps = {"tgft-producer-x.service": str(1000 * 1_000_000),
              "rtail-wake@operator.service": str(9000 * 1_000_000)}
    journal = ("1796750000 rtail-wake@operator.service: Failed with result 'exit-code'.\n" * 3)
    sites = {"tgft-producer-x.service": "/home/me/finest-tunes/.mishe-tauftauf",
             "rtail-wake@operator.service": "/home/me/reproducibility-tail/.mishe-tauftauf"}
    run = fake_run(listing, stamps, journal=journal, sites=sites)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600,
                              site_home="/home/me/mishe-tauftauf/.mishe-tauftauf")
    assert code == 2
    assert "tgft-producer-x.service [user] (/home/me/finest-tunes/.mishe-tauftauf)" in line
    assert "rtail-wake@operator.service [user] (/home/me/reproducibility-tail/.mishe-tauftauf)" in line


def test_unit_without_a_site_is_named_untagged_not_dropped(check):
    # gk-bot-watch.service carries no MISHE_SEED_HOME: it must stay visible, labelled unknown.
    listing = "gk-bot-watch.service loaded failed failed Check gk-bot\n"
    run = fake_run(listing, {"gk-bot-watch.service": str(1000 * 1_000_000)}, journal=None)
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600, site_home="/home/me/site")
    assert code == 2
    assert "gk-bot-watch.service" in line
    assert "site is unknown: gk-bot-watch.service [user]" in line

def test_only_the_blamed_units_are_tagged_with_a_site(check):
    # 2026-12-13: a fresh, non-repeating failed unit was tagged with its site next to the
    # repeating ones, so the line read as if 13 units were residue when 8 were.
    listing = ("tgft-repeating.service loaded failed failed Producer\n"
               "tgft-fresh.service loaded failed failed Producer\n")
    stamps = {"tgft-repeating.service": str((9000 - 1) * 1_000_000),
              "tgft-fresh.service": str((9000 - 1) * 1_000_000)}
    journal = "1796750000 tgft-repeating.service: Failed with result 'exit-code'.\n" * 3
    sites = {"tgft-repeating.service": "/home/me/finest-tunes/.mishe-tauftauf",
             "tgft-fresh.service": "/home/me/finest-tunes/.mishe-tauftauf"}
    run = fake_run(listing, stamps, journal=journal, sites=sites)
    code, line = check.sample(run, uptime=9000, max_age=3600, site_home="/home/me/site")
    assert code == 2
    assert "tgft-repeating.service [user] (/home/me/finest-tunes/.mishe-tauftauf)" in line
    assert "tgft-fresh.service" not in line


def test_without_site_home_the_line_is_unchanged(check):
    # No site configured: the check reads no Environment and adds no attribution.
    listing = "plant-y.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-y.service": str(1000 * 1_000_000)}, journal=None)
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "site" not in line


def test_fresh_single_failure_adds_no_site_noise(check):
    listing = "plant-x.service loaded failed failed Something\n"
    run = fake_run(listing, {"plant-x.service": str(9000 * 1_000_000)},
                   journal="plant-x.service: Failed with result 'exit-code'.\n",
                   sites={"plant-x.service": "/home/me/site"})
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600, site_home="/home/me/site")
    assert code == 0
    assert line.startswith("GREEN")


def test_one_batched_show_for_all_units(check):
    """2026-12-15: 16 failed units took 12.1 s in per-unit `systemctl show` calls on
    the CPU-bound slice, and at 15:48Z the producer hit EngineTimeout (31.4 s) after
    running 2.4 s at 15:26Z. All units come from one batched show call, whose blocks
    are blank-line separated in operand order."""
    listing = ("tgft-a.service loaded failed failed A\n"
               "tgft-b.service loaded failed failed B\n")
    calls: list[list[str]] = []
    run = fake_run(listing, {name: str(9000 * 1_000_000) for name in ("tgft-a.service", "tgft-b.service")},
                   sites={"tgft-a.service": "/home/me/site"}, calls=calls)
    check.sample(run, uptime=9000 + 60, max_age=3600, site_home="/home/me/site")
    shown = [args for args in calls if args[:3] == ["systemctl", "--user", "show"]]
    assert len(shown) == 1
    assert shown[0][3:5] == ["tgft-a.service", "tgft-b.service"]
    for args in shown:
        assert all(prop in args for prop in PROPERTIES)


def test_journal_search_is_filtered_by_journalctl(check):
    """The full 15-min user journal (7,710 lines at 15:51Z) stays out of this process:
    journalctl's --grep returns only the failure lines (122 then, byte-identical)."""
    listing = "tgft-a.service loaded failed failed A\n"
    calls: list[list[str]] = []
    run = fake_run(listing, {"tgft-a.service": str(9000 * 1_000_000)}, calls=calls)
    check.sample(run, uptime=9000 + 60, max_age=3600)
    journals = [args for args in calls if args and args[0] == "journalctl"]
    assert len(journals) == 1
    assert "--grep" in journals[0]
    assert check.FAILURE_MARK in journals[0]


def test_old_system_scope_residue_is_red(check):
    # 2026-12-16: mishe-containment-trip.service and plant-mishe-boot-admit.service sat
    # failed in the system manager for ~10-19 h while the user-only check read GREEN.
    system = ("mishe-containment-trip.service loaded failed failed Containment trip\n"
              "plant-mishe-boot-admit.service loaded failed failed Boot admit\n")
    stamps = {"mishe-containment-trip.service": str(1000 * 1_000_000),
              "plant-mishe-boot-admit.service": str(1000 * 1_000_000)}
    run = fake_run(system, stamps, system_listing="")
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "mishe-containment-trip.service [system] 120 min" in line
    assert "plant-mishe-boot-admit.service [system] 120 min" in line


def test_fresh_system_scope_repeat_is_red(check):
    system = "plant-x.service loaded failed failed System\n"
    journal = ("1796750000 plant-x.service: Failed with result 'exit-code'.\n"
               "1796750300 plant-x.service: Failed with result 'exit-code'.\n"
               "1796750600 plant-x.service: Failed with result 'exit-code'.\n")
    run = fake_run(system, {"plant-x.service": str(9000 * 1_000_000)},
                   system_listing="", system_journal=journal)
    code, line = check.sample(run, uptime=9000 + 60, max_age=3600)
    assert code == 2
    assert "plant-x.service [system] x3 over 10 min" in line


def test_same_name_in_both_scopes_is_two_units(check):
    # A unit name exists in each manager independently: both listings naming it must
    # count as two failed units, not one merged entry.
    listing = "shared.service loaded failed failed Shared\n"
    run = fake_run(listing, {"shared.service": str(1000 * 1_000_000)}, system_listing=listing)
    code, line = check.sample(run, uptime=1000 + 7200, max_age=3600)
    assert code == 2
    assert "2 failed manager unit(s)" in line
    assert "shared.service [system] 120 min" in line
    assert "shared.service [user] 120 min" in line


def test_unreadable_system_listing_is_unknown(check):
    # One scope unreadable is UNKNOWN, never a GREEN over the other scope alone.
    calls: list[list[str]] = []
    def run(args):
        if calls is not None:
            calls.append(args)
        if "list-units" in args and "--user" not in args:
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="denied")
        return fake_run("", {})(args)
    code, line = check.sample(run, uptime=500.0, max_age=3600)
    assert code == 3
    assert "system" in line

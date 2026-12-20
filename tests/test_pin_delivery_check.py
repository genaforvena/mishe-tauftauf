"""Controlled-failure tests for checks/pin-delivery.py (run from the committed check file).

The check is stdlib-only until it re-observes the delivery latch, and those tests import the
package their run pinned (``env PYTHONPATH=src``), so the latch assertions use the tree under test.
"""
import importlib.util
import json
from pathlib import Path
import shutil

import pytest

CHECK = Path(__file__).resolve().parents[1] / "checks" / "pin-delivery.py"
spec = importlib.util.spec_from_file_location("pin_delivery_check", CHECK)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

NOW = 1_000_000.0
SHA = "a" * 40


def _site(tmp_path, records, pointer=SHA):
    (tmp_path / "work" / "releases").mkdir(parents=True)
    for i, record in enumerate(records):
        (tmp_path / "work" / "releases" / f"{i}.json").write_text(json.dumps(record), encoding="utf-8")
    if pointer:
        package = tmp_path / "releases" / pointer / "src" / "mishe_tauftauf"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        (package / "__main__.py").write_text("from .cli import main\nraise SystemExit(main())\n", encoding="utf-8")
        (tmp_path / "runtime").mkdir()
        (tmp_path / "runtime" / "current").symlink_to(tmp_path / "releases" / pointer)
    return tmp_path


def _run(home, capsys, **extra):
    argv = ["--home", str(home), "--now", str(NOW)]
    code = check.main(argv)
    return code, capsys.readouterr()


def _rec(phase, **over):
    base = {"sha": SHA, "phase": phase, "created_at": NOW - 600, "paths": ["a"]}
    base.update(over)
    return base


def test_delivered_and_pointer_agrees_is_green(tmp_path, capsys):
    code, out = _run(_site(tmp_path, [_rec("delivered")]), capsys)
    assert code == 0 and "delivered" in out.out


def test_delivered_but_pointer_elsewhere_is_unknown(tmp_path, capsys):
    code, out = _run(_site(tmp_path, [_rec("delivered")], pointer="b" * 40), capsys)
    assert code == 3 and "runtime/current names" in out.err


def test_delivered_age_counts_from_delivery_not_promotion_start(tmp_path, capsys):
    """A slow promotion must not make the pin look older than it is (2026-11-18 05:52Z).

    The 2b5c27f5 promotion started 05:20Z and the pin moved at 05:51:56Z; the check still read
    "delivered 32 min ago" for a pin that had named the release for one minute.
    """
    rec = _rec("delivered", created_at=NOW - 600, delivered_at=NOW - 60)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "delivered 1 min ago" in out.out


def test_delivered_detail_shows_each_stage_duration(tmp_path, capsys):
    """The standing runtime question is answerable from the signal, not a raw-record dig."""
    rec = _rec("delivered", waiting_since=NOW - 540, activation_started_at=NOW - 120,
               delivered_at=NOW - 60)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "check 1m, wait 7m, activate 1m" in out.out


def test_failed_check_is_red_and_names_the_failing_test(tmp_path, capsys):
    rec = _rec("check-failed", check={"output": "..\nFAILED tests/test_x.py::test_y - boom\n1 failed"})
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 2 and "check-failed" in out.err and "tests/test_x.py::test_y" in out.err


def test_rolled_back_is_red_with_the_recorded_failure(tmp_path, capsys):
    code, out = _run(_site(tmp_path, [_rec("rolled-back", failure="functional probe failed")]), capsys)
    assert code == 2 and "functional probe failed" in out.err


def test_failed_check_names_lowercase_error_before_trailing_blank_lines(tmp_path, capsys):
    """2026-12-20 b22c20db: cargo --locked ended in blank lines, so the signal said no reason."""
    rec = _rec("check-failed", check={"output": (
        ".....\n5 passed\nbuild of mishe-role-view failed (101):\n"
        "error: cannot update the lock file Cargo.lock because --locked was passed\n"
        "help: remove the --locked flag\n\n")})
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 2 and "cannot update the lock file" in out.err


def test_delivery_busy_is_red_and_names_the_failure(tmp_path, capsys):
    # The promote writes delivery-busy only as it gives up, so a delivered run is not in flight.
    rec = _rec("delivery-busy", failure="dispatch lock still held after a 2400s activation hold")
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 2 and "activation hold" in out.err


def test_only_the_newest_record_counts(tmp_path, capsys):
    old = _rec("check-failed", created_at=NOW - 7200)
    new = _rec("delivered", created_at=NOW - 60)
    assert _run(_site(tmp_path, [old, new]), capsys)[0] == 0


def _latch(home):
    """The site's moving-pin-delivery registration and a 8000s-old VERIFIED reading (past max_age)."""
    from mishe_tauftauf import signal_store
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    signal_store.observe(home, "moving-pin-delivery", "VERIFIED", now=NOW - 8000,
                         source="release_promotion", event=SHA + ":delivered")
    return signal_store


def test_a_delivered_reading_refreshes_the_latch_and_keeps_its_value(tmp_path, capsys):
    """A quiet pin must not age the delivery latch to a false UNKNOWN (2026-11-17, fc834468)."""
    home = _site(tmp_path, [_rec("delivered")])
    signal_store = _latch(home)
    stale = signal_store.read(home, "moving-pin-delivery", now=NOW)
    assert stale.state == "UNKNOWN", "the fixture must start past max_age, or it proves nothing"
    stored = (home / "signals" / "moving-pin-delivery.json").read_bytes()

    code, out = _run(home, capsys)

    assert code == 0 and "delivered" in out.out
    reading = signal_store.read(home, "moving-pin-delivery", now=NOW)
    assert reading.state == "OK" and reading.value == "VERIFIED"
    assert (home / "signals" / "moving-pin-delivery.json").read_bytes() == stored, \
        "a refresh must not rewrite the reading (that would wake every subscriber)"
    assert (home / "signals" / "moving-pin-delivery.detail").exists() is False


def test_a_reading_the_sweep_turned_unknown_is_restored(tmp_path, capsys):
    """The sweep's UNKNOWN is not permanent: the record still says the outcome (2026-11-17 15:01:42Z)."""
    home = _site(tmp_path, [_rec("delivered")])
    signal_store = _latch(home)
    signal_store.observe_unknown(home, "moving-pin-delivery", now=NOW,
                                 reason="expired after 7200s without observation", source="release_promotion")
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"

    code, out = _run(home, capsys)

    assert code == 0 and "delivered" in out.out
    stored = signal_store.recorded(home, "moving-pin-delivery")
    assert stored["state"] == "OK" and stored["value"] == "VERIFIED"
    assert stored["event"] == SHA + ":delivered", "the restored reading keeps the promotion's event"


def test_a_latch_that_was_never_observed_stays_unobserved(tmp_path, capsys):
    """A refresh creates no reading: a missing monitor must still age to UNKNOWN."""
    home = _site(tmp_path, [_rec("delivered")])
    from mishe_tauftauf import signal_store
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])

    assert _run(home, capsys)[0] == 0

    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"
    assert not (home / "signals" / "moving-pin-delivery.seen").exists()


def test_a_pointer_that_disagrees_does_not_refresh_the_latch(tmp_path, capsys):
    """Only a verified reading refreshes: an UNKNOWN must not be kept warm."""
    home = _site(tmp_path, [_rec("delivered")], pointer="b" * 40)
    _latch(home)

    assert _run(home, capsys)[0] == 3

    assert abs((home / "signals" / "moving-pin-delivery.seen").stat().st_mtime - (NOW - 8000)) < 1


def test_a_matching_pointer_without_its_package_is_red(tmp_path, capsys):
    home = _site(tmp_path, [_rec("delivered")])
    shutil.rmtree(home / "releases" / SHA / "src" / "mishe_tauftauf")
    signal_store = _latch(home)

    code, output = _run(home, capsys)

    assert code == 2
    assert "runtime package is missing" in output.err
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"


def test_a_matching_pointer_without_its_entry_point_is_red(tmp_path, capsys):
    home = _site(tmp_path, [_rec("delivered")])
    (home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py").unlink(missing_ok=True)

    code, output = _run(home, capsys)

    assert code == 2
    assert "__main__.py is missing" in output.err


def test_an_empty_entry_point_is_red_not_green(tmp_path, capsys):
    home = _site(tmp_path, [_rec("delivered")])
    (home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py").write_text("\n  \n", encoding="utf-8")

    code, output = _run(home, capsys)

    assert code == 2
    assert "__main__.py is missing" in output.err


@pytest.mark.parametrize("source", ["# only a comment\n", "# one\n# two\n", '"""just a docstring"""\n', "def (:\n",
                                    "from .cli import main\n",
                                    "from .cli import main\n\nif __name__ == '__main__':\n    pass\n",
                                    "from .cli import main\n\ndef _unused():\n    main()\n",
                                    "from .cli import main\n\nf = lambda: main()\n",
                                    "from .cli import main\n\nif __name__ != '__main__':\n    main()\n",
                                    'print("hi")\n',
                                    'if __name__ == "__main__":\n    print("hi")\n',
                                    'len([])\n', "''.join([])\n"])
def test_an_entry_point_that_runs_nothing_is_red_not_green(tmp_path, capsys, source):
    home = _site(tmp_path, [_rec("delivered")])
    (home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py").write_text(source, encoding="utf-8")

    code, output = _run(home, capsys)

    assert code == 2
    assert "__main__.py is missing" in output.err


def test_an_entry_point_with_a_statement_after_a_comment_is_green(tmp_path, capsys):
    home = _site(tmp_path, [_rec("delivered")])
    (home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py").write_text(
        "# entry\nimport sys\nsys.exit(0)\n", encoding="utf-8")

    code, _output = _run(home, capsys)

    assert code == 0


@pytest.mark.parametrize("target_kind", ["missing", "file", "loop"])
def test_an_unusable_pointer_is_unknown_and_does_not_refresh_the_latch(tmp_path, capsys, target_kind):
    home = _site(tmp_path, [_rec("delivered")])
    target = home / "releases" / SHA
    shutil.rmtree(target)
    if target_kind == "file":
        target.touch()
    elif target_kind == "loop":
        target.symlink_to(target.name)
    signal_store = _latch(home)

    code, output = _run(home, capsys)

    assert code == 3
    assert "runtime/current" in output.err
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"


def test_running_is_green_until_stuck_then_unknown(tmp_path, capsys, monkeypatch):
    assert _run(_site(tmp_path, [_rec("checking", created_at=NOW - 300)]), capsys)[0] == 0
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    stuck = tmp_path / "b"
    stuck.mkdir()
    assert _run(_site(stuck, [_rec("checking", created_at=NOW - 7200)]), capsys)[0] == 3


def test_stuck_running_with_a_dead_process_is_red_naming_a_dead_run(tmp_path, capsys, monkeypatch):
    # 2026-12-13: reboot killed d326a898 mid-wait; the phase was never rewritten, so
    # pin-delivery read UNKNOWN for 5h over a process that was gone.
    monkeypatch.setattr(check, "promote_is_live", lambda record: False)
    code, out = _run(_site(tmp_path, [_rec("checking", created_at=NOW - 7200)]), capsys)
    assert code == 2 and "dead run" in out.err


def test_stuck_running_with_untellable_liveness_stays_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: None)
    code, out = _run(_site(tmp_path, [_rec("checking", created_at=NOW - 7200)]), capsys)
    assert code == 3 and "liveness cannot be told" in out.err


def test_stuck_running_with_a_live_process_stays_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    code, out = _run(_site(tmp_path, [_rec("checking", created_at=NOW - 7200)]), capsys)
    assert code == 3 and "dead run" not in out.err


@pytest.mark.parametrize("phase", ["checking", "waiting-for-wakes", "activating"])
def test_in_flight_promotion_detects_damage_to_the_current_pin(tmp_path, capsys, phase):
    candidate = "b" * 40
    promotion = _rec(phase, sha=candidate, previous=SHA, created_at=NOW - 300)
    home = _site(tmp_path, [_rec("delivered"), promotion])
    target = home / "releases" / SHA
    assert _run(home, capsys)[0] == 0

    shutil.rmtree(target / "src" / "mishe_tauftauf")
    code, output = _run(home, capsys)
    assert code == 2
    assert f"{candidate[:8]} is {phase}" in output.err
    assert f"runtime package is missing from {target}" in output.err

    shutil.rmtree(target)
    code, output = _run(home, capsys)
    assert code == 3
    assert "runtime/current is unusable" in output.err


def test_in_flight_activation_accepts_the_pin_after_the_flip(tmp_path, capsys):
    code, output = _run(_site(tmp_path, [_rec("activating", previous="b" * 40, activated=True)]), capsys)
    assert code == 0 and "activating" in output.out


def test_activation_pin_flip_without_recorded_activation_is_unknown(tmp_path, capsys):
    promotion = _rec("activating", previous="b" * 40, activated=False)
    code, output = _run(_site(tmp_path, [promotion]), capsys)
    assert code == 3
    assert "names its candidate, but the record does not confirm activation" in output.err


def test_dead_unconfirmed_activation_past_the_bound_is_red_not_unknown_forever(tmp_path, capsys, monkeypatch):
    # 2026-12-15 f4a4e1f9: pin flipped, promotion died in sync before the
    # activated save. Past the stuck bound with no live process it must read
    # RED (dead run), not UNKNOWN forever pre-empting the dead-run aging.
    monkeypatch.setattr(check, "promote_is_live", lambda record: False)
    dead = _rec("activating", previous="b" * 40, activated=False,
                created_at=NOW - 9000, activation_started_at=NOW - 7200)
    code, output = _run(_site(tmp_path, [dead]), capsys)
    assert code == 2 and "never confirmed activation" in output.err and "dead run" in output.err


def test_live_unconfirmed_activation_past_the_bound_stays_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    live = _rec("activating", previous="b" * 40, activated=False,
                created_at=NOW - 9000, activation_started_at=NOW - 7200)
    code, output = _run(_site(tmp_path, [live]), capsys)
    assert code == 3 and "does not confirm activation" in output.err


@pytest.mark.parametrize("phase", ["checking", "waiting-for-wakes", "activating"])
def test_an_orphaned_running_record_is_unknown_once_the_pin_moved_past_it(tmp_path, capsys, phase):
    # The pin names a later release than this record's candidate and previous: the record is orphaned.
    orphan = _rec(phase, sha="c" * 40, previous="b" * 40, created_at=NOW - 300)
    code, output = _run(_site(tmp_path, [orphan], pointer=SHA), capsys)
    assert code == 3
    assert "neither its candidate nor its previous release; the record is orphaned" in output.err


def test_a_superseded_orphan_reads_the_delivered_pin_record(tmp_path, capsys):
    # 2026-12-14: a96c771c created 07:47:52 delivered 08:17; the ca31eafa retry
    # created 20s later stayed waiting-for-wakes and was newest by created_at,
    # so the pin read UNKNOWN though it named a verified delivered release.
    orphan = _rec("waiting-for-wakes", sha="c" * 40, previous="b" * 40,
                  created_at=NOW - 100, waiting_since=NOW - 90)
    delivered = _rec("delivered", sha=SHA, previous="b" * 40,
                     created_at=NOW - 120, delivered_at=NOW - 60)
    code, out = _run(_site(tmp_path, [orphan, delivered], pointer=SHA), capsys)
    assert code == 0 and "delivered 1 min ago" in out.out


def test_a_running_record_whose_pin_is_its_previous_release_stays_green(tmp_path, capsys):
    running = _rec("waiting-for-wakes", sha="c" * 40, previous=SHA, created_at=NOW - 300, waiting_since=NOW - 60)
    assert _run(_site(tmp_path, [running], pointer=SHA), capsys)[0] == 0


def test_a_long_check_does_not_age_the_wait_that_follows_it(tmp_path, capsys):
    """The check stage can take 25 min and a healthy wait for the dispatch lock 50 more.

    Measured from ``created_at`` a live promotion passed --stuck-min 60 and read UNKNOWN for
    waiting on wakes that had to finish first (2026-11-18, the 632f743e cadence promotion).
    """
    rec = _rec("waiting-for-wakes", created_at=NOW - 5400, waiting_since=NOW - 300)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "waiting-for-wakes (5 min)" in out.out


def test_a_wait_that_overran_its_own_start_is_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    rec = _rec("waiting-for-wakes", created_at=NOW - 9000, waiting_since=NOW - 5400)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 3 and "has been waiting-for-wakes for 90 min" in out.err

def test_a_wait_within_its_own_activation_hold_is_green(tmp_path, capsys):
    """A promotion waiting on a wake with a legal 4200 s cap must not read UNKNOWN at minute 61.

    activation_hold_s is the bound the promotion used (the site hard cap plus the quiet poll),
    so a 66-minute wait within a 72-minute hold is healthy, not stuck.
    """
    rec = _rec("waiting-for-wakes", created_at=NOW - 9000, waiting_since=NOW - 4000,
               activation_hold_s=4320.0, quiet_poll_s=120)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "waiting-for-wakes (67 min)" in out.out


def test_a_wait_past_its_own_activation_hold_is_unknown(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    rec = _rec("waiting-for-wakes", created_at=NOW - 12000, waiting_since=NOW - 4500,
               activation_hold_s=4320.0, quiet_poll_s=120)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 3 and "has been waiting-for-wakes for 75 min" in out.err


def test_a_short_activation_hold_does_not_lower_the_default_bound(tmp_path, capsys):
    """A record stamped with a shorter hold must not make the check stricter than --stuck-min."""
    rec = _rec("waiting-for-wakes", created_at=NOW - 5400, waiting_since=NOW - 3000,
               activation_hold_s=600.0)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "waiting-for-wakes (50 min)" in out.out


def test_activation_is_aged_from_its_own_start(tmp_path, capsys):
    rec = _rec("activating", created_at=NOW - 9000, activation_started_at=NOW - 120, activated=True)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 0 and "activating (2 min)" in out.out


def test_a_legacy_running_record_without_a_stamp_keeps_the_old_reading(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(check, "promote_is_live", lambda record: True)
    rec = _rec("waiting-for-wakes", created_at=NOW - 5400)
    code, out = _run(_site(tmp_path, [rec]), capsys)
    assert code == 3 and "has been waiting-for-wakes for 90 min" in out.err


def test_no_record_is_unknown(tmp_path, capsys):
    (tmp_path / "work" / "releases").mkdir(parents=True)
    assert _run(tmp_path, capsys)[0] == 3


def test_a_corrupt_newest_record_is_unknown_not_green(tmp_path, capsys):
    """A record that cannot be parsed is not skipped in silence.

    This is the defect the review of the 2026-11-14 release named on
    2026-11-15: ``newest()`` skipped any record that failed to parse, so a
    corrupt or torn record was passed over and an OLDER record answered
    instead.  With the older record saying "delivered" and the pointer
    naming that same sha, the check reported GREEN -- a healthy pin, while
    the record of the promotion that actually happened was unreadable.

    The newest promotion is then UNKNOWN.  Which record is newest cannot be
    known from a file that does not parse, so the check must not pass on the
    ones it can read.
    """
    home = _site(tmp_path, [_rec("delivered", created_at=NOW - 7200)])
    (home / "work" / "releases" / "9.json").write_text(
        '{"sha": "bbbb", "phase": "delivered", "created_at":', encoding="utf-8")
    code, out = _run(home, capsys)
    assert code == 3
    assert "could not be read" in out.err


def test_a_corrupt_record_alongside_a_good_newest_is_unknown(tmp_path, capsys):
    """A corrupt record is UNKNOWN even when a readable record is newer.

    A corrupt record cannot be ordered against a readable one, so the
    check cannot claim the readable one is the newest promotion.
    """
    home = _site(tmp_path, [_rec("delivered", created_at=NOW - 60)])
    (home / "work" / "releases" / "9.json").write_text("{not json", encoding="utf-8")
    code, out = _run(home, capsys)
    assert code == 3
    assert "could not be read" in out.err


def test_a_declared_non_promotion_record_does_not_make_the_pin_unknown(tmp_path, capsys):
    """A review-observation is not a torn promotion (2026-12-10).

    ``work/releases`` also holds a reviewer's finding on one release, written
    as ``{"kind": "review-observation", ...}`` with ``recorded_at`` and no
    ``created_at``. Treating it as an unorderable promotion made pin-delivery
    UNKNOWN for a healthy pin; a record that declares itself something other
    than a promotion is skipped by that declaration.
    """
    home = _site(tmp_path, [_rec("delivered")])
    (home / "work" / "releases" / "mishe-release-review-observation-2aec.json").write_text(
        json.dumps({"kind": "review-observation", "reviewer_role": "docs", "sha": SHA,
                    "review_state_kept": "action-needed", "recorded_at": NOW - 60,
                    "observed_at": NOW - 30}), encoding="utf-8")
    code, out = _run(home, capsys)
    assert code == 0 and "delivered" in out.out


def test_a_promotion_record_without_a_creation_time_is_still_unknown(tmp_path, capsys):
    """The kind skip is not a way around the unorderable-record rule.

    A record that is a promotion (no ``kind``, or ``kind`` promotion) but has
    no usable ``created_at`` could still describe the newest promotion, so the
    check must stay UNKNOWN rather than pass on an older readable record.
    """
    home = _site(tmp_path, [_rec("delivered")])
    (home / "work" / "releases" / "9.json").write_text(
        json.dumps({"kind": "promotion", "sha": SHA, "phase": "delivered"}), encoding="utf-8")
    code, out = _run(home, capsys)
    assert code == 3 and "could not be read" in out.err


@pytest.mark.parametrize("malformed", [
    [],
    {},
    {"created_at": "later"},
    {"created_at": True},
    {"created_at": float("nan")},
    {"created_at": float("inf")},
    {"created_at": 10**400},
], ids=["non-object", "missing-time", "string-time", "boolean-time",
        "nan-time", "infinite-time", "oversized-time"])
def test_an_unorderable_record_makes_an_earlier_delivery_unknown(tmp_path, capsys, malformed):
    home = _site(tmp_path, [_rec("delivered"), malformed])
    signal_store = _latch(home)

    code, out = _run(home, capsys)

    assert code == 3
    assert "1.json could not be read" in out.err
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"


@pytest.mark.parametrize("test, dispatches", [
    ('"__main__" != __name__', False),
    ('not __name__ == "__main__"', False),
    ('not ("__main__" == __name__)', False),
    ('not (__name__ != "__main__")', True),
    ('"__main__" == __name__', True),
])
def test_reversed_and_negated_main_guards_follow_python_m(test, dispatches):
    """The guard shapes the field review named: a reversed or negated test decides what python -m runs."""
    import ast
    tree = ast.parse(f"from .cli import main\n\nif {test}:\n    main()\n")
    calls = [n for n in check._import_time_nodes(tree) if isinstance(n, ast.Call)]
    assert bool(calls) is dispatches


def test_a_call_under_an_inverted_main_guard_is_not_a_dispatch():
    """python -m runs the module with __name__ == "__main__"; a call that runs only when it is not is no dispatch."""
    import ast
    body = "from .cli import main\n\nif __name__ != '__main__':\n    main()\nelse:\n    main()\n"
    tree = ast.parse(body)
    calls = [n for n in check._import_time_nodes(tree) if isinstance(n, ast.Call)]
    assert len(calls) == 1 and calls[0].lineno == 6


@pytest.mark.parametrize("binding", [
    "from .cli import help\n",
    "if __name__ == '__main__':\n    from .cli import help\n",
])
def test_a_builtin_named_import_is_a_dispatch_not_the_builtin(tmp_path, capsys, binding):
    home = _site(tmp_path, [_rec("delivered")])
    (home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py").write_text(
        binding + "raise SystemExit(help())\n", encoding="utf-8")

    code, _ = _run(home, capsys)

    assert code == 0


@pytest.mark.parametrize("prefix", [
    "def unused():\n    help = 1\n",
    "async def unused():\n    from .cli import help\n",
    "def unused():\n    def help():\n        pass\n",
    "if __name__ != '__main__':\n    from .cli import help\n",
], ids=["local-assignment", "local-import", "nested-def", "unreached-import"])
def test_a_builtin_called_from_the_module_ignores_unreached_bindings(tmp_path, capsys, prefix):
    home = _site(tmp_path, [_rec("delivered")])
    entry = home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py"
    entry.write_text(prefix + 'help("hi")\n', encoding="utf-8")
    signal_store = _latch(home)

    code, output = _run(home, capsys)

    assert code == 2
    assert "__main__.py is missing" in output.err
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"


@pytest.mark.parametrize("prefix", [
    "class Unused:\n    help = 1\n",
    "class Unused:\n    from .cli import help\n",
    "_ = [help for help in range(3)]\n",
    "_ = {help: 1 for help in range(3)}\n",
], ids=["class-assignment", "class-import", "list-comprehension", "dict-comprehension"])
def test_a_class_body_or_comprehension_binding_does_not_shadow_a_builtin(tmp_path, capsys, prefix):
    home = _site(tmp_path, [_rec("delivered")])
    entry = home / "releases" / SHA / "src" / "mishe_tauftauf" / "__main__.py"
    entry.write_text(prefix + 'help("hi")\n', encoding="utf-8")
    signal_store = _latch(home)

    code, output = _run(home, capsys)

    assert code == 2
    assert "__main__.py is missing" in output.err
    assert signal_store.read(home, "moving-pin-delivery", now=NOW).state == "UNKNOWN"

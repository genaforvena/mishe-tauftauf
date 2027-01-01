"""signal-coverage: the signal of signals — every registered signal has a live producer,
a subscriber and a response; UNKNOWN when coverage itself cannot be judged."""
from __future__ import annotations

import importlib.util
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "signal_coverage", Path(__file__).parent.parent / "checks" / "signal-coverage.py")
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

NOW = 10_000_000.0
MAX_AGE = 1800.0


def site(tmp_path, registry=None, *, with_registry=True):
    sigdir = tmp_path / "signals"
    sigdir.mkdir(parents=True, exist_ok=True)
    if with_registry:
        (sigdir / "registry.json").write_text(json.dumps(registry or {}))
    return tmp_path, sigdir


def register_entry(max_age=MAX_AGE, subscribers=("steward",), registered_at=NOW - 3600, wake_on="change"):
    return {"max_age": max_age, "subscribers": list(subscribers),
            "registered_at": registered_at, "wake_on": wake_on}


def observed(sigdir, name, value="GREEN", *, at=NOW - 60, state="OK", seen=None):
    (sigdir / f"{name}.json").write_text(json.dumps(
        {"event": None, "observed_at": at, "reason": "", "rev": 1, "source": "test",
         "state": state, "value": value}))
    (sigdir / f"{name}.seen").touch()
    stamp = seen if seen is not None else at
    os.utime(sigdir / f"{name}.seen", (stamp, stamp))


def _clear_systemctl(monkeypatch):
    # A readable systemctl with no failed units: /bin/true exits 0 and prints nothing.
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", "/bin/true")


def _unreadable_systemctl(monkeypatch):
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", "/nonexistent-systemctl")


def test_registry_unreadable_is_unknown(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, with_registry=False)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 3 and report["verdict"] == "UNKNOWN"


def test_green_when_every_registered_signal_is_fresh_and_answered(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"budget-opencode-go": register_entry(),
                                   "signal-coverage": register_entry()})
    observed(sigdir, "budget-opencode-go", seen=NOW - 60)
    observed(sigdir, "signal-coverage", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0 and report["verdict"] == "GREEN"
    assert report["counts"]["ok"] == 2
    assert "budget-window-care: budget-opencode-go=GREEN" in report["detail"]


def test_never_observed_past_grace_is_unmeasured_red(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"orphan-duty": register_entry(registered_at=NOW - 10 * MAX_AGE)})
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unmeasured: orphan-duty") for c in report["causes"])


def test_never_observed_inside_grace_is_a_note_not_a_cause(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"fresh-duty": register_entry(registered_at=NOW - MAX_AGE / 2)})
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert any("inside grace" in n for n in report["counts"]["notes"])


def test_stale_freshness_stamp_is_red(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"sleepy": register_entry()})
    observed(sigdir, "sleepy", seen=NOW - 5 * MAX_AGE)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("stale: sleepy") for c in report["causes"])


def test_stale_signal_with_unexpired_disposition_is_a_note(tmp_path, monkeypatch):
    """An event-driven signal ages its freshness stamp in silence (a call event after a day
    without a call); a resolver's recorded answer answers the stale finding too."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"talk": {**register_entry(), "reoffer": 3600.0}})
    observed(sigdir, "talk", value=None, state="UNKNOWN",
             at=NOW - 5 * MAX_AGE, seen=NOW - 5 * MAX_AGE)
    dispositions.set_disposition(home, "talk", "known", "senses", "no calls for 24 h",
                                 ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("stale: talk") for c in report["causes"])
    assert any("talk: stale dispositioned known by senses" in n for n in report["counts"]["notes"])


def test_expired_disposition_returns_the_stale_finding(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"talk": {**register_entry(), "reoffer": 3600.0}})
    observed(sigdir, "talk", value=None, state="UNKNOWN",
             at=NOW - 5 * MAX_AGE, seen=NOW - 5 * MAX_AGE)
    dispositions.set_disposition(home, "talk", "known", "senses", "no calls for 24 h",
                                 ttl=600, now=NOW - 3600)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("stale: talk") for c in report["causes"])


def test_stale_known_disposition_without_recheck_wake_is_a_cause(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"talk": register_entry()})  # no reoffer
    observed(sigdir, "talk", value=None, state="UNKNOWN",
             at=NOW - 5 * MAX_AGE, seen=NOW - 5 * MAX_AGE)
    dispositions.set_disposition(home, "talk", "known", "senses", "no calls for 24 h",
                                 ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unserveable-disposition: talk") for c in report["causes"])
    assert not any(c.startswith("stale: talk") for c in report["causes"])


def test_producer_that_ran_on_time_with_stale_input_is_not_a_missed_cadence(tmp_path, monkeypatch):
    """household-phones: the producer runs every 2 min and exits UNKNOWN (input stale). The reading is
    untouched, so the freshness stamp ages; the cadence heartbeat keeps the producer judged on time, and
    the stale input is judged as an ignored UNKNOWN instead of a missed cadence."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 5 * MAX_AGE, seen=NOW - 5 * MAX_AGE)
    (sigdir / "phones.ran").touch()
    os.utime(sigdir / "phones.ran", (NOW - 60, NOW - 60))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any(c.startswith("stale: phones") for c in report["causes"])
    assert any(c.startswith("ignored") and "phones" in c for c in report["causes"])
    assert code == 2


def test_fresh_unknown_reobservation_does_not_reset_ignored_bound(tmp_path, monkeypatch):
    """A live producer that keeps declaring UNKNOWN refreshes observed_at and appends
    UNKNOWN edges every run; the incident age still comes from its first UNKNOWN turn
    (novice-unaided stayed UNKNOWN 30 h while signal-coverage saw only a fresh reading)."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"novice-unaided": register_entry(
        max_age=10800.0, subscribers=("novice",))})
    turned = NOW - 30 * 3600
    observed(sigdir, "novice-unaided", value=None, state="UNKNOWN", at=NOW - 60, seen=NOW - 60)
    rows = [
        {"name": "novice-unaided", "state": "UNKNOWN", "value": None, "at": turned,
         "reason": "needs 2 unaided passes"},
        {"name": "novice-unaided", "state": "UNKNOWN", "value": None, "at": NOW - 1800,
         "reason": "UNKNOWN novice-unaided: needs 2 unaided passes"},
        {"name": "novice-unaided", "state": "UNKNOWN", "value": None, "at": NOW - 60,
         "reason": "UNKNOWN novice-unaided: needs 2 unaided passes"},
    ]
    (sigdir / "edges.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored: novice-unaided")]
    assert code == 2 and cause, report["causes"]
    assert "unchanged 30.0 h > bound 6.0 h" in cause[0]
    assert "subscriber novice owns the answer" in cause[0]


def test_no_heartbeat_still_reports_missed_cadence(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"sleepy": register_entry()})
    observed(sigdir, "sleepy", seen=NOW - 5 * MAX_AGE)
    (sigdir / "sleepy.ran").touch()
    os.utime(sigdir / "sleepy.ran", (NOW - 4 * MAX_AGE, NOW - 4 * MAX_AGE))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert any(c.startswith("stale: sleepy") for c in report["causes"])


def wake_file(home, role, start, *, yield_at=None, output_at=None):
    """One wake record: the name carries the start; yield/output mtimes carry the end."""
    d = home / "wakes"
    d.mkdir(parents=True, exist_ok=True)
    key = f"wake-{role}-{int(start * 1e9)}"
    (d / f"{key}.prompt.md").write_text("dossier", encoding="utf-8")
    for suffix, at in ((".yield.json", yield_at), (".prompt.out.jsonl", output_at)):
        if at is not None:
            path = d / f"{key}{suffix}"
            path.write_text("{}", encoding="utf-8")
            os.utime(path, (at, at))


def test_ownerless_red_is_attended_by_any_wake(tmp_path, monkeypatch):
    """No subscriber means nobody was named, not that no one may attend.

    bssh's mirrored budget probes register with subscribers=(); the check judged
    them by that empty list and called a 9 h RED unattended while builder wakes
    ran (2026-12-14). Any wake after the turn attends an ownerless signal.
    """
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"budget-opencode-go": register_entry(subscribers=())})
    observed(sigdir, "budget-opencode-go", "RED", at=NOW - 9 * 3600, seen=NOW - 60)
    wake_file(home, "builder", NOW - 600, yield_at=NOW - 540)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any(c.startswith("unattended-red: budget-opencode-go") for c in report["causes"])


def test_ownerless_red_with_no_wake_since_turn_is_still_unattended(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"budget-opencode-go": register_entry(subscribers=())})
    observed(sigdir, "budget-opencode-go", "RED", at=NOW - 1200, seen=NOW - 60)
    wake_file(home, "builder", NOW - 3000, yield_at=NOW - 2400)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: budget-opencode-go") for c in report["causes"])


def test_ignored_reading_without_a_subscriber_names_no_empty_owner(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"budget-opencode-go": register_entry(subscribers=())})
    observed(sigdir, "budget-opencode-go", "UNKNOWN", at=NOW - 9 * 3600, seen=NOW - 60, state="UNKNOWN")
    (home / "wakes").mkdir()
    code, report = mod.run(home, NOW, sigdir=sigdir)
    ignored = [c for c in report["causes"] if c.startswith("ignored: budget-opencode-go")]
    assert ignored and "subscriber  owns" not in ignored[0]
    assert "no subscriber registered" in ignored[0]

def test_red_reading_unchanged_past_bound_is_ignored(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"parked": register_entry()})
    observed(sigdir, "parked", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    wake_file(home, "steward", NOW - 3 * MAX_AGE + 60, yield_at=NOW - 3 * MAX_AGE + 120)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: parked") for c in report["causes"])
    assert not any(c.startswith("unattended-red") for c in report["causes"])


def test_legacy_suffixed_signal_disposition_is_named_as_not_an_answer(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"wake-waste": register_entry(subscribers=("health",))})
    observed(sigdir, "wake-waste", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    wake_file(home, "health", NOW - 3 * MAX_AGE + 60, yield_at=NOW - 3 * MAX_AGE + 120)
    (home / "dispositions").mkdir(parents=True, exist_ok=True)
    (home / "dispositions" / "wake-waste_iceman-429.json").write_text(json.dumps({
        "key": "wake-waste:iceman-429", "kind": "known", "owner": "steward",
        "evidence": "legacy suffixed answer", "created": NOW - 120,
        "recheck_at": NOW + 3600}), encoding="utf-8")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    ignored = [c for c in report["causes"] if c.startswith("ignored: wake-waste")]
    assert ignored and "no disposition" in ignored[0]
    assert "wake-waste:iceman-429" in ignored[0]
    assert "bare name" in ignored[0]


def test_note_red_observation_is_not_unattended_or_ignored(tmp_path, monkeypatch):
    """A wake_on=note watch records RED without waking, so coverage must not wake its owner either."""
    _clear_systemctl(monkeypatch)
    entry = register_entry()
    entry["wake_on"] = "note"
    home, sigdir = site(tmp_path, {"band": entry})
    observed(sigdir, "band", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any("band" in c for c in report["causes"])
    assert any("band" in n and "wake_on=note" in n for n in report["counts"]["notes"])


def test_unexpired_disposition_parks_an_ignored_reading(tmp_path, monkeypatch):
    """The resolver's recorded answer is read back: a past-bound UNKNOWN with an unexpired
    disposition is a note, not an ignored cause (household-phones was flagged despite one)."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": {**register_entry(), "reoffer": 3600.0}})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    dispositions.set_disposition(home, "phones", "known", "senses", "redmi10 stale",
                                 ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any("phones" in c for c in report["causes"])
    assert any("dispositioned known by senses" in n for n in report["counts"]["notes"])


def test_operator_parked_role_answers_its_own_ignored_signal(tmp_path, monkeypatch):
    """A role intentionally absent (parked:<name>) is read back for its signal: a past-bound
    UNKNOWN is a note, not an ignored cause (audio-hint-livingroom, DM #300947)."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"mic": {**register_entry(), "reoffer": 3600.0}})
    observed(sigdir, "mic", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    dispositions.park(home, "mic", "operator", "DM #300947 listener stays disabled",
                      ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any("mic" in c for c in report["causes"])
    assert any("dispositioned parked by operator" in n for n in report["counts"]["notes"])


def test_expired_disposition_returns_the_ignored_finding(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    dispositions.set_disposition(home, "phones", "known", "senses", "redmi10 stale",
                                 ttl=600, now=NOW - 3600)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored") and "phones" in c]
    assert cause, report["causes"]
    # The finding returns with the resolver and deadline named, so no one has to
    # open the disposition file to learn who owes the recheck (budget-opencode-go,
    # 2026-11-20 11:38Z).
    due = datetime.fromtimestamp(NOW - 3600 + 600, timezone.utc)
    assert f"known disposition by senses lapsed {due:%H:%M:%SZ}" in cause[0]


def test_lapsed_disposition_names_hold_that_predates_deadline(tmp_path, monkeypatch):
    """A hold spanning the recheck deadline can suppress starts; keep the finding RED
    while directing the resolver to retry after release."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 300
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=due - 600)
    hold = home / "hold"
    hold.write_text("promotion: short activation hold; wakes resume automatically pid=123")
    os.utime(hold, (due - 1, due - 1))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored") and "phones" in c]
    assert code == 2 and cause, report
    assert "promotion hold (writer pid 123) predates the recheck deadline" in cause[0]
    assert "recheck after release" in cause[0]


def test_hold_started_after_deadline_does_not_explain_lapse(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 300
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=due - 600)
    hold = home / "hold"
    hold.write_text("maintenance")
    os.utime(hold, (due + 1, due + 1))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored") and "phones" in c]
    assert code == 2 and cause, report
    assert "recheck that resolver" in cause[0]
    assert "predates the recheck deadline" not in cause[0]


def test_lapsed_disposition_names_resolver_wake_after_deadline(tmp_path, monkeypatch):
    """2026-11-30 budget-codex: the recheck woke steward 40 min late and the answer was
    not renewed for 2 h more; a waking health must see that the resolver had the lapse."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 3600 + 600
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=NOW - 3600)
    wake_file(home, "senses", due + 100, yield_at=due + 200)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored") and "phones" in c]
    assert cause, report["causes"]
    # The wake proves the resolver ran, not that it answered: the record is still expired.
    assert "resolver senses woken since, answer not renewed" in cause[0]


def test_lapsed_disposition_with_live_resolver_wake_is_pending(tmp_path, monkeypatch):
    """A resolver wake started after the lapse and still running is rechecking, not a lapse
    to escalate: 2026-12-20 health renewed the 09:08Z lapse at 09:16:18Z, 46 s after this
    check woke steward while the health wake unit was alive."""
    _wake_systemctl(monkeypatch, tmp_path, "active")
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "health", "stale",
                                 ttl=600, now=due - 600)
    wake_file(home, "health", due + 100, output_at=NOW - 10)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("ignored: phones") for c in report["causes"])
    assert any("phones: UNKNOWN recheck in progress" in n and "resolver health" in n
               for n in report["counts"]["notes"])


def test_live_unit_with_wake_started_before_lapse_still_reports_ignored(tmp_path, monkeypatch):
    """Only a wake that started after the lapse can be expected to renew it."""
    _wake_systemctl(monkeypatch, tmp_path, "active")
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "health", "stale",
                                 ttl=600, now=due - 600)
    wake_file(home, "health", due - 100, output_at=NOW - 10)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_with_no_resolver_wake_says_so(tmp_path, monkeypatch):
    # The positive clause was the only one said aloud: with no wake since the deadline the
    # cause stopped at "recheck that resolver", so a reader could not tell "woken, did not
    # renew" from "never woken". Both are measured from the wake files; say the negative.
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=NOW - 3600)
    wake_file(home, "senses", NOW - 7200, yield_at=NOW - 7100)  # before the deadline
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored") and "phones" in c]
    assert cause, report["causes"]
    assert "resolver senses not woken since the lapse" in cause[0]
    assert "woken since, answer not renewed" not in cause[0]

def test_lapsed_disposition_with_queued_resolver_unit_is_pending(tmp_path, monkeypatch):
    """2026-12-21: health's recheck unit waited behind the serial dispatch slot while its
    dispositions lapsed; coverage raised ignored RED and woke steward for a normal queue wait.
    A live started-but-unbegun recheck unit is the recheck in progress, not a lapse."""
    _wake_systemctl(monkeypatch, tmp_path, "activating")
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "health", "stale",
                                 ttl=600, now=due - 600)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": due + 100}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("ignored: phones") for c in report["causes"])
    assert any("phones: UNKNOWN recheck queued" in n
               and "wake unit started for health is queued behind running wake steward" in n
               for n in report["counts"]["notes"])


def test_lapsed_disposition_with_dead_queued_resolver_unit_stays_ignored(tmp_path, monkeypatch):
    """The queued-recheck deferral fails closed: an inactive unit leaves the lapse RED."""
    _wake_systemctl(monkeypatch, tmp_path, "inactive")
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "health", "stale",
                                 ttl=600, now=due - 600)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": due + 100}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_with_stale_queued_resolver_start_stays_ignored(tmp_path, monkeypatch):
    """A queued recheck start past the 30-minute lock-wait bound cannot defer the lapse."""
    _wake_systemctl(monkeypatch, tmp_path, "activating")
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 3600
    dispositions.set_disposition(home, "phones", "known", "health", "stale",
                                 ttl=600, now=due - 600)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": due + 100}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def _hold_site(tmp_path, *, pid=None, mtime=None, reason="promotion: short activation hold; "
               "wakes resume automatically"):
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": {**register_entry(), "reoffer": 3600.0}})
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=due - 600)
    text = reason + (f" pid={pid}" if pid is not None else "")
    hold = home / "hold"
    hold.write_text(text)
    stamp = mtime if mtime is not None else due - 100
    os.utime(hold, (stamp, stamp))
    return home, sigdir, due


def test_lapsed_disposition_fenced_by_promotion_hold_is_held(tmp_path, monkeypatch):
    """A routine promotion hold fences every wake start until release; the resolver's
    recheck stays owed (wake._start reports held and requests nothing), so the lapsed
    disposition is held, not ignored. 2026-12-23 household-*, disk-budget and others."""
    _clear_systemctl(monkeypatch)
    home, sigdir, _due = _hold_site(tmp_path, pid=os.getpid())
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("ignored: phones") for c in report["causes"])
    assert any("phones: UNKNOWN recheck held" in n and "promotion hold active" in n
               for n in report["counts"]["notes"])


def test_lapsed_disposition_hold_with_dead_writer_stays_ignored(tmp_path, monkeypatch):
    """A promotion hold whose writer is gone cannot defer the lapse; the doctor clears it."""
    _clear_systemctl(monkeypatch)
    home, sigdir, _due = _hold_site(tmp_path, pid=999999999)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_hold_past_activation_bound_stays_ignored(tmp_path, monkeypatch):
    """A hold that outlived the activation hold bound no longer defers the lapse."""
    _clear_systemctl(monkeypatch)
    home, sigdir, due = _hold_site(tmp_path, pid=os.getpid(), mtime=NOW - 3000)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_hold_started_after_deadline_stays_ignored(tmp_path, monkeypatch):
    """A hold that began after the disposition lapsed cannot excuse the lapse."""
    _clear_systemctl(monkeypatch)
    home, sigdir, _due = _hold_site(tmp_path, pid=os.getpid())
    due = NOW - 600
    os.utime(home / "hold", (due + 100, due + 100))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_manual_hold_stays_ignored(tmp_path, monkeypatch):
    """Only a promotion hold has a known release; a manual hold has none and fails closed."""
    _clear_systemctl(monkeypatch)
    home, sigdir, _due = _hold_site(tmp_path, pid=os.getpid(), reason="manual maintenance")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_lapsed_disposition_under_hold_without_recheck_wake_stays_ignored(tmp_path, monkeypatch):
    """A hold cannot defer a disposition whose recheck is never armed."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})  # no reoffer
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    due = NOW - 600
    dispositions.set_disposition(home, "phones", "known", "senses", "stale",
                                 ttl=600, now=due - 600)
    hold = home / "hold"
    hold.write_text(f"promotion: short activation hold; wakes resume automatically pid={os.getpid()}")
    os.utime(hold, (due - 100, due - 100))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") for c in report["causes"])


def test_known_disposition_without_recheck_wake_is_a_cause(tmp_path, monkeypatch):
    """2026-11-20 budget-claude: a recorded answer is only an answer if its recheck can
    wake someone. settle (yielding.py:220) arms the recheck only with a reoffer and a
    subscriber; without them the disposition's deadline lapses unserved while this check
    still reports the finding as dispositioned."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": register_entry()})  # no reoffer
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "phones", "RED", at=turned, seen=NOW - 60)
    wake_file(home, "steward", turned + 60, yield_at=turned + 120)
    dispositions.set_disposition(home, "phones", "known", "steward", "forecast",
                                 ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unserveable-disposition: phones") for c in report["causes"])
    assert not any(c.startswith("ignored: phones") for c in report["causes"])
    assert report["counts"]["unserveable"] == 1


def test_servable_known_disposition_stays_only_a_note(tmp_path, monkeypatch):
    """With reoffer and a subscriber the recheck can be armed, so the disposition still
    answers the RED; the new cause must not double-count or narrow existing coverage."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    assert not mod._recheck_servable({"reoffer": 3600.0, "subscribers": []})
    assert mod._recheck_servable({"reoffer": 3600.0, "subscribers": ["steward"]})
    home, sigdir = site(tmp_path, {"phones": {**register_entry(), "reoffer": 3600.0}})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "phones", "RED", at=turned, seen=NOW - 60)
    wake_file(home, "steward", turned + 60, yield_at=turned + 120)
    dispositions.set_disposition(home, "phones", "known", "steward", "forecast",
                                 ttl=3600, now=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any("phones" in c for c in report["causes"])
    assert report["counts"]["unserveable"] == 0
    assert any("dispositioned known by steward" in n for n in report["counts"]["notes"])


def test_disposition_before_current_red_turn_does_not_answer_it(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": {**register_entry(), "reoffer": 3600.0}})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "phones", "RED", at=turned, seen=NOW - 60)
    wake_file(home, "steward", turned + 60, yield_at=turned + 120)
    dispositions.set_disposition(home, "phones", "known", "senses", "only the previous incident",
                                 ttl=7200, now=turned - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: phones") and "predates the current reading" in c
               for c in report["causes"])


def test_predates_clause_names_registered_resolver_beside_answer_author(tmp_path, monkeypatch):
    """The answer's author need not be the role registered to resolve the signal. A cause that
    says only "that resolver" sends the reader to the author while the registration names
    someone else, so both are said when they differ (observed live 2026-12-13: rssi-motion's
    lapsed answer is senses' while the reader has only the cause text)."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    entry = {**register_entry(), "reoffer": 3600.0, "resolver": "genome"}
    home, sigdir = site(tmp_path, {"phones": entry})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "phones", "RED", at=turned, seen=NOW - 60)
    wake_file(home, "steward", turned + 60, yield_at=turned + 120)
    dispositions.set_disposition(home, "phones", "known", "senses", "only the previous incident",
                                 ttl=7200, now=turned - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    cause = [c for c in report["causes"] if c.startswith("ignored: phones")]
    assert cause, report["causes"]
    assert "known disposition by senses (registered resolver genome) predates" in cause[0]


def test_predates_clause_does_not_repeat_a_matching_resolver(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    entry = {**register_entry(), "reoffer": 3600.0, "resolver": "senses"}
    home, sigdir = site(tmp_path, {"phones": entry})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "phones", "RED", at=turned, seen=NOW - 60)
    wake_file(home, "steward", turned + 60, yield_at=turned + 120)
    dispositions.set_disposition(home, "phones", "known", "senses", "only the previous incident",
                                 ttl=7200, now=turned - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    cause = [c for c in report["causes"] if c.startswith("ignored: phones")]
    assert cause, report["causes"]
    assert "known disposition by senses predates" in cause[0]
    assert "(registered resolver" not in cause[0]


def test_ignored_without_disposition_names_the_subscriber(tmp_path, monkeypatch):
    """Live 2026-12-13: ci, outer-pane-code, vartmp-fs-stall and audio-hint-livingroom read
    beyond bound with no disposition, and the cause named no owner at all."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"phones": register_entry(subscribers=("genome",))})
    observed(sigdir, "phones", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    cause = [c for c in report["causes"] if c.startswith("ignored: phones")]
    assert cause, report["causes"]
    assert "no disposition; subscriber genome owns the answer" in cause[0]


def test_known_disposition_for_an_older_red_still_answers_a_later_unknown(tmp_path, monkeypatch):
    """2026-12-09 household-phones: the record was renewed while the signal read UNKNOWN,
    after an older RED. The stored reading's observed_at is the newest UNKNOWN edge, but
    the UNKNOWN run began before the answer: the answer answers the same incident, and the
    predates clause must compare against the turn, not the newest edge of the run."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"phones": {**register_entry(), "reoffer": 3600.0}})
    red_turn = NOW - 6000
    unknown_turn = red_turn + 300
    answered = unknown_turn + 600
    later_unknown = NOW - 4000  # past the 2 * max_age bound, after the answer
    assert red_turn < unknown_turn < answered < later_unknown
    wake_file(home, "steward", red_turn + 60, yield_at=red_turn + 120)
    dispositions.set_disposition(home, "phones", "known", "steward", "resolver reading it",
                                 ttl=7200, now=answered)
    (sigdir / "phones.ran").touch()  # the producer is alive; the reading is old, not stale
    observed(sigdir, "phones", value=None, state="UNKNOWN", at=later_unknown, seen=NOW - 60)
    (sigdir / "edges.jsonl").write_text("".join(
        json.dumps(row) + "\n" for row in (
            {"name": "phones", "state": "OK", "value": "RED", "at": red_turn},
            {"name": "phones", "state": "UNKNOWN", "value": None, "at": unknown_turn},
            {"name": "phones", "state": "UNKNOWN", "value": None, "at": later_unknown})))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any(c.startswith("ignored: phones") for c in report["causes"])
    assert any("phones: UNKNOWN dispositioned known by steward" in n
               for n in report["counts"]["notes"])


def test_parked_role_before_current_red_turn_still_answers_it(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"mic": {**register_entry(), "reoffer": 3600.0}})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "mic", value=None, state="UNKNOWN", at=turned, seen=NOW - 60)
    dispositions.park(home, "mic", "operator", "listener intentionally disabled",
                      ttl=7200, now=turned - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert any("dispositioned parked by operator" in n for n in report["counts"]["notes"])


def test_disposition_for_a_red_run_split_by_an_unknown_gap_still_answers_it(tmp_path, monkeypatch):
    """2026-12-09 budget-codex: RED, then UNKNOWN while the provider windows expired, then
    RED again for the same spent 7d window. UNKNOWN is not measured, not recovery: the
    answer given during the run answers the later RED too, and the predates clause must
    not read the UNKNOWN gap as a new incident."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"codex": {**register_entry(), "reoffer": 3600.0}})
    red_turn = NOW - 9000
    gap = red_turn + 300
    answered = gap + 600      # the answer is renewed while the run is RED
    later_red = NOW - 4000    # past the 2 * max_age bound
    assert red_turn < gap < answered < later_red
    # The steward's wake crosses the later RED edge: attendance is measured from the turn,
    # and this test is about the disposition, not about who was awake.
    wake_file(home, "steward", later_red + 60, yield_at=later_red + 120)
    dispositions.set_disposition(home, "codex", "known", "steward", "spent 7d window",
                                 ttl=4 * 3600, now=answered)
    (sigdir / "codex.ran").touch()
    observed(sigdir, "codex", "RED", at=later_red, seen=NOW - 60)
    (sigdir / "edges.jsonl").write_text("".join(
        json.dumps(row) + "\n" for row in (
            {"name": "codex", "state": "OK", "value": "RED", "at": red_turn},
            {"name": "codex", "state": "UNKNOWN", "value": None, "at": gap},
            {"name": "codex", "state": "OK", "value": "RED", "at": later_red})))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any(c.startswith("ignored: codex") for c in report["causes"])
    assert any("codex: RED dispositioned known by steward" in n
               for n in report["counts"]["notes"])


def test_non_parked_record_under_parked_key_cannot_answer_signal(tmp_path, monkeypatch):
    """A parked:mic record that is not parked must not answer mic on the reader's side.

    The writer now refuses this (set_disposition, 2026-12-08), so the record is
    written directly: the reader must still stay safe against one already on disk.
    """
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"mic": {**register_entry(), "reoffer": 3600.0}})
    turned = NOW - 3 * MAX_AGE
    observed(sigdir, "mic", value=None, state="UNKNOWN", at=turned, seen=NOW - 60)
    (home / "dispositions").mkdir(parents=True, exist_ok=True)
    (home / "dispositions" / "parked_mic.json").write_text(json.dumps(
        {"key": "parked:mic", "kind": "known", "owner": "operator",
         "evidence": "not a parked record", "created": turned - 60, "recheck_at": turned + 7140}))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("ignored: mic") for c in report["causes"])


def test_fresh_red_reading_is_pending_not_ignored(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"just-moved": register_entry()})
    observed(sigdir, "just-moved", "RED", at=NOW - 60, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert any("response pending" in n for n in report["counts"]["notes"])


def test_self_stale_producer_is_named_red(tmp_path, monkeypatch):
    """Ilya DM #303234: the exercised stale-producer case — this producer missed its
    cadence, and the check must name itself RED instead of reporting coverage GREEN."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"signal-coverage": register_entry(),
                                    "healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    observed(sigdir, "signal-coverage", "GREEN", at=NOW - 60, seen=NOW - 10 * MAX_AGE)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("self stale") for c in report["causes"])
    assert report["self"].startswith("self stamp")


def test_self_before_first_registration_is_not_a_cause(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0 and "first run" in report["self"]


def test_orphan_signal_files_are_unheard_detail_not_cause(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    observed(sigdir, "legacy-orphan")           # on disk, not in registry
    (sigdir / "units.memory.json").write_text("{}")   # unit memory, never a signal
    (sigdir / "repo-change-cursors.json").write_text("{}")   # subscriber cursor, never a signal
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert report["counts"]["unheard"] == 1
    assert "legacy-orphan" in report["detail"]
    assert "repo-change-cursors" not in report["detail"]


def test_failing_producer_unit_is_red(tmp_path, monkeypatch):
    fake = tmp_path / "fake-systemctl"
    fake.write_text("#!/bin/sh\nif [ \"$1\" = \"--user\" ]; then "
                    "echo 'mishe-producer-x.service loaded failed failed'; exit 0; fi\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", str(fake))
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("failing-producer units") for c in report["causes"])


def test_unreadable_systemctl_is_reported_not_assumed(tmp_path, monkeypatch):
    _unreadable_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 3 and report["verdict"] == "UNKNOWN"
    assert any("unit state unmeasured" in n for n in report["counts"]["notes"])


def test_unmeasured_budget_account_rides_in_the_report(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    (home / "engine").mkdir()
    (home / "engine" / "budget.json").write_text(
        json.dumps({"accounts": {"go-a": {}, "mystery-b": {}}}))
    code, report = mod.run(home, NOW, sigdir=sigdir,
                           repo=Path(__file__).parent.parent)
    assert code == 0   # go-a is covered by the manifest; mystery-b is report-only
    assert report["unmeasured_accounts"] == ["mystery-b"]


def test_missing_budget_file_is_a_note_not_a_verdict(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    observed(sigdir, "healthy", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir,
                           repo=Path(__file__).parent.parent)
    assert code == 0
    assert any("budget.json unmeasured" in n for n in report["counts"]["notes"])


def test_unattended_red_is_a_cause_naming_signal_and_owner(tmp_path, monkeypatch):
    """Ilya DM #303254: doctor RED stood with no owner wake — the class names both."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") and "health" in c
               for c in report["causes"])
    assert report["counts"]["unattended"] == 1


def test_unattended_red_past_the_ignored_bound_stays_unattended(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    (home / "wakes").mkdir()
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])
    assert not any(c.startswith("ignored: doctor") for c in report["causes"])


def test_owner_wake_since_the_turn_attends_the_red(tmp_path, monkeypatch):
    """The clearing: once an owner wake crossed the turn, the accusation is gone."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    wake_file(home, "health", NOW - 600, yield_at=NOW - 540)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any(c.startswith("unattended-red") for c in report["causes"])
    assert any("response pending" in n for n in report["counts"]["notes"])


def test_owner_wake_running_across_the_turn_attends(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    wake_file(home, "health", NOW - 1800, output_at=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any(c.startswith("unattended-red") for c in report["causes"])


def test_owner_wake_ended_before_the_turn_does_not_attend(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    wake_file(home, "health", NOW - 3000, yield_at=NOW - 2400)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_verdict_coverage_answer_is_not_called_unattended(tmp_path, monkeypatch):
    """owed.verdict_covered damps the owner's repeat RED; signal-coverage must not call that
    RED unattended and wake the owner through its own edge, defeating the answer."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",), wake_on="state")})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "cursors").mkdir()
    (home / "cursors" / "health.json").write_text(json.dumps(
        {"owed_at": {"doctor": [NOW - 7200, "RED", "old reason"]}}))
    dispositions.set_disposition(home, "doctor", "known", "health", "repeat RED",
                                 ttl=7200, now=NOW - 3600, coverage="verdict")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("unattended-red: doctor") for c in report["causes"])
    assert any("doctor: RED dispositioned known by health (verdict coverage)" in n
               for n in report["counts"]["notes"])


def test_expired_verdict_coverage_answer_stays_unattended(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",), wake_on="state")})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "cursors").mkdir()
    (home / "cursors" / "health.json").write_text(json.dumps(
        {"owed_at": {"doctor": [NOW - 7200, "RED", "old reason"]}}))
    dispositions.set_disposition(home, "doctor", "known", "health", "short answer",
                                 ttl=600, now=NOW - 3600, coverage="verdict")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_incident_only_disposition_does_not_hide_unattended_red(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "cursors").mkdir()
    (home / "cursors" / "health.json").write_text(json.dumps(
        {"owed_at": {"doctor": [NOW - 7200, "RED", "old reason"]}}))
    dispositions.set_disposition(home, "doctor", "known", "health", "one incident",
                                 ttl=7200, now=NOW - 3600)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_ignored_red_after_new_turn_honors_verdict_coverage(tmp_path, monkeypatch):
    """A coverage=verdict answer covers the whole verdict, not only the RED turn it
    answered: a later same-word RED is neither unattended nor an ignored reading."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",), wake_on="state")})
    observed(sigdir, "doctor", "RED", at=NOW - 4000, seen=NOW - 60)
    wake_file(home, "health", NOW - 200, yield_at=NOW - 60)
    (home / "cursors").mkdir()
    (home / "cursors" / "health.json").write_text(json.dumps(
        {"owed_at": {"doctor": [NOW - 7200, "RED", "old reason"]}}))
    dispositions.set_disposition(home, "doctor", "known", "health", "repeat RED",
                                 ttl=7200, now=NOW - 5000, coverage="verdict")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("ignored: doctor") for c in report["causes"])
    assert any("doctor: RED dispositioned known by health (verdict coverage)" in n
               for n in report["counts"]["notes"])


def test_ignored_unknown_after_new_turn_honors_verdict_coverage(tmp_path, monkeypatch):
    """An UNKNOWN reading's owed anchor stores value None; a coverage=verdict answer for that
    verdict word still covers a later UNKNOWN turn after a GREEN gap (household-mouth quiet room)."""
    _clear_systemctl(monkeypatch)
    from mishe_tauftauf import dispositions
    home, sigdir = site(tmp_path, {"mouth": register_entry(max_age=1200, subscribers=("speaker",), wake_on="state")})
    observed(sigdir, "mouth", None, at=NOW - 4000, seen=NOW - 60, state="UNKNOWN")
    (home / "cursors").mkdir()
    (home / "cursors" / "speaker.json").write_text(json.dumps(
        {"owed_at": {"mouth": [NOW - 7200, None, "UNKNOWN mouth: quiet room"]}}))
    dispositions.set_disposition(home, "mouth", "known", "speaker", "quiet room by design",
                                 ttl=12 * 3600, now=NOW - 5000, coverage="verdict")
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0, report["causes"]
    assert not any(c.startswith("ignored: mouth") for c in report["causes"])
    assert any("mouth: UNKNOWN dispositioned known by speaker (verdict coverage)" in n
               for n in report["counts"]["notes"])


def _wake_systemctl(monkeypatch, tmp_path, state="activating"):
    """Fake systemctl: no failed producers, and wake units report the given ActiveState."""
    fake = tmp_path / "fake-systemctl"
    fake.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"--user\" ] && [ \"$2\" = \"--failed\" ]; then exit 0; fi\n"
        "if [ \"$1\" = \"--user\" ] && [ \"$2\" = \"show\" ]; then\n"
        "  for arg in \"$@\"; do\n"
        "    case \"$arg\" in\n"
        "      mishe-wake@*.service)\n"
        f"        printf 'Id=%s\\nActiveState={state}\\n\\n' \"$arg\"\n"
        "        ;;\n"
        "    esac\n"
        "  done\n"
        "  exit 0\n"
        "fi\n"
        "exit 0\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", str(fake))


def test_queued_owner_wake_behind_live_dispatch_is_pending_not_unattended(tmp_path, monkeypatch):
    """A started unit waiting for the serial dispatch slot is already scheduled, not unattended."""
    _wake_systemctl(monkeypatch, tmp_path, "activating")
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 600}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any(c.startswith("unattended-red: doctor") for c in report["causes"])
    assert any("doctor: RED pending" in n and "queued behind" in n
               for n in report["counts"]["notes"])


def test_dead_queued_owner_unit_is_still_unattended(tmp_path, monkeypatch):
    """A start row whose unit exited or crashed before dispatch cannot mask the RED."""
    _wake_systemctl(monkeypatch, tmp_path, "inactive")
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 600}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_unmeasured_wake_unit_state_stays_unattended(tmp_path, monkeypatch):
    """An unreadable unit probe is not proof the wake is alive; the reading stays unattended."""
    _clear_systemctl(monkeypatch)  # /bin/true exits 0 with empty output: unmeasured
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 600}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_started_owner_wake_without_live_dispatch_is_still_unattended(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 600}))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_queued_owner_start_past_lock_wait_is_unattended(tmp_path, monkeypatch):
    """A start that outwaited the wake's lock-wait bound left no live unit; do not mask it."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 7200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 3600}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_skipped_owner_start_does_not_count_as_queued(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    (home / "wakes").mkdir()
    (home / "dispatch").mkdir()
    (home / "wake-start-ledger.json").write_text(json.dumps({"health": NOW - 600}))
    (home / "wake-skip-ledger.json").write_text(json.dumps({"health": NOW - 500}))
    import fcntl
    with (home / "dispatch" / ".dispatch.run-steward").open("a+") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_owner_wake_across_incident_turn_attends_later_red_edge(tmp_path, monkeypatch):
    """A RED run split by an UNKNOWN gap is one incident: a wake that crossed the
    first RED attends the later re-observation too (turn_at), it is not unattended
    again on the newest edge (household-phones / budget-codex, 2026-12-09)."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    first_red = NOW - 5000
    gap = first_red + 300
    later_red = NOW - 1200
    observed(sigdir, "doctor", "RED", at=later_red, seen=NOW - 60)
    (sigdir / "edges.jsonl").write_text("".join(
        json.dumps(row) + "\n" for row in (
            {"name": "doctor", "state": "OK", "value": "RED", "at": first_red},
            {"name": "doctor", "state": "UNKNOWN", "value": None, "at": gap},
            {"name": "doctor", "state": "OK", "value": "RED", "at": later_red})))
    # The owner wake ran after the first RED but ended before the later edge.
    wake_file(home, "health", first_red + 600, yield_at=first_red + 700)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any(c.startswith("unattended-red: doctor") for c in report["causes"])


def test_fresh_red_inside_15_min_is_pending_not_unattended(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 600, seen=NOW - 60)
    (home / "wakes").mkdir()
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any(c.startswith("unattended-red") for c in report["causes"])


def test_unreadable_wake_evidence_is_a_note_not_an_accusation(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"doctor": register_entry(subscribers=("health",))})
    observed(sigdir, "doctor", "RED", at=NOW - 1200, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)   # no wakes/ directory at all
    assert code == 0
    assert any("wake evidence unmeasured" in n for n in report["counts"]["notes"])
    assert not any(c.startswith("unattended-red") for c in report["causes"])


def test_own_red_reading_is_not_ignored_by_itself(tmp_path, monkeypatch):
    # The self reading is recomputed every run and judged by its own stamp (the self
    # check). Judging its previous RED as "ignored" locks the verdict RED: nothing can
    # clear it until the stale self reading does, and it never does.
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"signal-coverage": register_entry(max_age=3600)})
    observed(sigdir, "signal-coverage", "RED", at=NOW - 5 * 3600, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert not any("signal-coverage reading" in c for c in report["causes"])


def provider_record(home, accounts, *, age=60):
    path = home / "operator" / "autonomy-repair-20261106" / "provider-budget-latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"state": "RED", "reason": "", "accounts": accounts}))
    stamp = NOW - age
    os.utime(path, (stamp, stamp))


def _covered_site(tmp_path):
    home, sigdir = site(tmp_path, {"doctor": register_entry()})
    observed(sigdir, "doctor", seen=NOW - 60)
    return home, sigdir


def test_red_provider_verdict_without_a_signal_is_dark(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _covered_site(tmp_path)
    provider_record(home, {"codex-a": {"state": "RED",
                                      "reason": "7d RUNS OUT BEFORE RESET (67% used)"}})
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert any(c.startswith("dark-provider-verdict: codex-a")
               and "no registered signal budget-codex" in c
               and "67% used" in c for c in report["causes"])
    assert report["counts"]["dark_providers"] == 1


def test_dispositioned_dark_verdict_names_owner_and_keeps_red(tmp_path, monkeypatch):
    from mishe_tauftauf import dispositions
    _clear_systemctl(monkeypatch)
    home, sigdir = _covered_site(tmp_path)
    provider_record(home, {"codex-a": {"state": "RED",
                                      "reason": "7d RUNS OUT BEFORE RESET (68% used)"}})
    dispositions.set_disposition(home, "budget-codex", "known", "steward",
                                 "weekly forecast", ttl=86400, now=NOW)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    cause = [c for c in report["causes"] if c.startswith("dark-provider-verdict: codex-a")][0]
    assert "dispositioned known by steward" in cause
    assert "no registered signal budget-codex" in cause
    assert "register it with a reoffer" not in cause
    assert report["counts"]["dark_providers"] == 1


def test_expired_dark_disposition_restores_register_instruction(tmp_path, monkeypatch):
    from mishe_tauftauf import dispositions
    _clear_systemctl(monkeypatch)
    home, sigdir = _covered_site(tmp_path)
    provider_record(home, {"codex-a": {"state": "RED", "reason": "7d RUNS OUT BEFORE RESET"}})
    dispositions.set_disposition(home, "budget-codex", "known", "steward",
                                 "old forecast", ttl=60, now=NOW - 120)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    cause = [c for c in report["causes"] if c.startswith("dark-provider-verdict: codex-a")][0]
    assert "register it with a reoffer" in cause
    assert "dispositioned known by" not in cause


def test_registered_codex_usage_signal_is_named_beside_the_publisher_verdict(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    registry = {"doctor": register_entry(),
                "budget-codex": register_entry(registered_at=NOW - 60)}
    home, sigdir = site(tmp_path, registry)
    observed(sigdir, "doctor", seen=NOW - 60)
    observed(sigdir, "budget-codex", "GREEN", seen=NOW - 60)
    provider_record(home, {"codex-a": {"state": "RED",
                                      "reason": "5h RUNS OUT BEFORE RESET (28% used)"}})
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert report["counts"]["dark_providers"] == 0
    assert "budget-codex=GREEN" in report["detail"]
    assert ("codex-a=RED (publisher includes burn forecasts, budget-codex checks spent windows)"
            in report["detail"])


def test_stale_provider_record_is_a_note_not_a_finding(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _covered_site(tmp_path)
    provider_record(home, {"codex-a": {"state": "RED", "reason": "old"}}, age=7200)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert any("provider verdicts unmeasured" in n for n in report["counts"]["notes"])
    assert not any(c.startswith("dark-provider-verdict") for c in report["causes"])


def test_green_unregistered_verdict_is_not_a_dark_lane(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _covered_site(tmp_path)
    provider_record(home, {"codex-a": {"state": "GREEN", "reason": "windows satisfy policy"}})
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0
    assert "codex-a=GREEN (NO signal budget-codex)" in report["detail"]
    assert not any(c.startswith("dark-provider-verdict") for c in report["causes"])


def _two_ignored(tmp_path, *, second_at):
    """Two RED readings unchanged past the bound; the second's age is a parameter."""
    home, sigdir = site(tmp_path, {"alpha": register_entry(), "beta": register_entry()})
    observed(sigdir, "alpha", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    observed(sigdir, "beta", "RED", at=second_at, seen=NOW - 60)
    wake_file(home, "steward", NOW - 3 * MAX_AGE + 60, yield_at=NOW - 3 * MAX_AGE + 120)
    return home, sigdir


def _event_line(report):
    return [line for line in report["detail"].splitlines() if line.startswith(mod.EVENT_MARK)]


def test_event_is_stable_when_only_age_grows(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _two_ignored(tmp_path / "a", second_at=NOW - 3 * MAX_AGE)
    _, first = mod.run(home, NOW, sigdir=sigdir)
    for name in ("alpha", "beta"):   # the producer keeps beating, so only the lapse ages
        os.utime(sigdir / f"{name}.seen", (NOW + 3540, NOW + 3540))
    _, later = mod.run(home, NOW + 3600, sigdir=sigdir)
    assert _event_line(first) and _event_line(first) == _event_line(later)


def test_event_moves_when_a_new_lapse_joins_the_red(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _two_ignored(tmp_path / "b", second_at=NOW - 60)
    _, one = mod.run(home, NOW, sigdir=sigdir)
    observed(sigdir, "beta", "RED", at=NOW - 3 * MAX_AGE, seen=NOW - 60)
    _, two = mod.run(home, NOW, sigdir=sigdir)
    assert _event_line(one) != _event_line(two)
    assert len(two["causes"]) == 2 and len(one["causes"]) == 1


def test_event_moves_when_one_lapse_clears_and_another_keeps_red(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = _two_ignored(tmp_path / "c", second_at=NOW - 3 * MAX_AGE)
    _, both = mod.run(home, NOW, sigdir=sigdir)
    observed(sigdir, "beta", "GREEN", at=NOW - 60, seen=NOW - 60)
    _, one = mod.run(home, NOW, sigdir=sigdir)
    assert one["verdict"] == "RED" and _event_line(both) != _event_line(one)


def test_green_run_declares_no_event(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"ok": register_entry()})
    observed(sigdir, "ok", "GREEN", at=NOW - 60, seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 0 and _event_line(report) == []


def test_null_registration_entry_is_unknown_not_a_green_coverage(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"ok": register_entry()})
    observed(sigdir, "ok", "GREEN", at=NOW - 60, seen=NOW - 60)
    registry = json.loads((sigdir / "registry.json").read_text())
    registry["broken"] = None
    (sigdir / "registry.json").write_text(json.dumps(registry))
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert report["verdict"] == "UNKNOWN" and "broken" in report["cause"]
    assert code == mod.UNKNOWN


def test_unknown_cli_prints_the_cause_and_exits_with_its_code(tmp_path, monkeypatch, capsys):
    _clear_systemctl(monkeypatch)
    home, _ = site(tmp_path, with_registry=False)
    assert mod.main(["--home", str(home)]) == 3
    out = capsys.readouterr().out
    assert "registry.json unreadable" in out and "signal-coverage: UNKNOWN" in out


def test_producer_reads_the_declared_event_and_keeps_it_out_of_the_reason(tmp_path):
    import sys
    sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
    from mishe_tauftauf import signal_store
    detail = tmp_path / "x.detail"
    detail.write_text("signal-coverage: RED: ignored: alpha\nignored: alpha\nsignal-event: abc123def456aa11\n")
    from mishe_tauftauf import coverage_event
    assert coverage_event.declared_event("signal-coverage", detail) == "abc123def456aa11"
    # Only the declaring duty may declare: another check's prose line is never an event.
    assert coverage_event.declared_event("devto", detail) is None
    prose = tmp_path / "z.detail"
    prose.write_text("ok\nsignal-event: ordinary prose one\n")
    assert coverage_event.declared_event("devto", prose) is None
    plain = tmp_path / "y.detail"
    plain.write_text("check failed\n")
    assert coverage_event.declared_event("signal-coverage", plain) is None
    home = tmp_path / "home"
    home.mkdir()
    signal_store.register(home, "gamma", max_age=600.0, subscribers=("steward",), now=NOW)
    assert signal_store.observe(home, "gamma", "RED", now=NOW, source="t", event="e1", reason="r")
    assert not signal_store.observe(home, "gamma", "RED", now=NOW, source="t", event="e1", reason="r")
    assert signal_store.observe(home, "gamma", "RED", now=NOW, source="t", event="e2", reason="r")


def test_gate_skips_count_only_the_named_producer(monkeypatch):
    # A stale producer's gap is a containment skip when its own unit was skipped by the condition gate.
    # 'devto' must not absorb 'devto-article-duplication' skips (the .service suffix keeps names apart).
    journal = "\n".join([
        "mishe-producer-devto-article-duplication.service - Mishe producer devto-article-duplication was skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "mishe-producer-devto.service - Mishe producer devto was skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "mishe-producer-signal-coverage.service - Mishe producer signal-coverage was skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "mishe-producer-signal-coverage.service - Mishe producer signal-coverage started.",
    ])


    class Done:
        returncode = 0

        def __init__(self, unit=None):
            # journalctl is now asked for one unit; the fake journal keeps only its lines.
            self.stdout = "\n".join(line for line in journal.splitlines()
                                    if unit is None or unit in line)

    monkeypatch.setattr(mod.subprocess, "run",
                        lambda argv, *a, **k: Done(argv[argv.index("-u") + 1] if "-u" in argv else None))
    assert mod._gate_skips("devto", 0, 10) == 1
    assert mod._gate_skips("signal-coverage", 0, 10) == 1
    assert mod._gate_skips("observer-checks", 0, 10) == 0


def test_stale_signal_names_skips_of_its_differently_named_producer(tmp_path, monkeypatch):
    """text-around-us-delivery is emitted by the text-around-us-digest duty. A 2026-12-17 gap
    was 19 containment-gate skips of mishe-producer-text-around-us-digest.service, but the
    stale cause said 'producer missed cadence' because _gate_skips queried the signal name."""
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"text-around-us-delivery": register_entry()})
    (sigdir / "text-around-us-delivery.json").write_text(json.dumps(
        {"event": None, "observed_at": NOW - 5 * MAX_AGE, "reason": "expired", "rev": 1,
         "source": "text-around-us-digest", "state": "UNKNOWN", "value": None}))
    (sigdir / "text-around-us-delivery.seen").touch()
    os.utime(sigdir / "text-around-us-delivery.seen", (NOW - 5 * MAX_AGE, NOW - 5 * MAX_AGE))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "duties.json").write_text(json.dumps(
        {"duties": [{"name": "text-around-us-digest"}]}))
    journal = "\n".join([
        "mishe-producer-text-around-us-digest.service - Mishe producer text-around-us-digest was skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
        "mishe-producer-text-around-us-digest.service - Mishe producer text-around-us-digest was skipped because of an unmet condition check (ConditionPathExists=!/var/lib/mishe-containment/tripped).",
    ])

    class Done:
        returncode = 0

        def __init__(self, argv):
            if "-u" not in argv:
                self.stdout = ""
                return
            unit = argv[argv.index("-u") + 1]
            self.stdout = "\n".join(line for line in journal.splitlines() if unit in line)

    monkeypatch.setattr(mod.subprocess, "run", lambda argv, *a, **k: Done(argv))
    code, report = mod.run(home, NOW, repo=repo, sigdir=sigdir)
    assert code == 2
    assert any("2 run(s) skipped by the containment condition" in c
               for c in report["causes"]), report["causes"]


def test_gate_skips_unreadable_journal_is_unknown(monkeypatch):
    class Failed:
        returncode = 1
        stdout = ""

    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: Failed())
    assert mod._gate_skips("devto", 0, 10) is None


def test_wake_waste_may_declare_a_stable_incident_event(tmp_path):
    from mishe_tauftauf import coverage_event
    detail = tmp_path / "wake-waste.detail"
    detail.write_text("wake-waste: RED retained incident\nsignal-event: abc123def456aa11\n")
    assert coverage_event.declared_event("wake-waste", detail) == "abc123def456aa11"
    assert coverage_event.without_event("wake-waste: RED retained incident\nsignal-event: abc123def456aa11",
                                        "abc123def456aa11") == "wake-waste: RED retained incident"


def test_budget_reading_that_is_not_an_object_does_not_crash(tmp_path, monkeypatch):
    # Review finding on fbe75f5c: a budget signal file holding a JSON list or string
    # made reading.get() raise AttributeError instead of a verdict.
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"budget-opencode-go": register_entry(),
                                   "signal-coverage": register_entry()})
    (sigdir / "budget-opencode-go.json").write_text(json.dumps(["not", "an", "object"]))
    (sigdir / "budget-opencode-go.seen").touch()
    observed(sigdir, "signal-coverage", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert "budget-window-care: budget-opencode-go=unmeasured" in report["detail"]


def test_absent_dispositions_directory_is_zero_records_not_unreadable(tmp_path, monkeypatch):
    _clear_systemctl(monkeypatch)
    home, sigdir = site(tmp_path, {"signal-coverage": register_entry()})
    observed(sigdir, "signal-coverage", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert not any("disposition hygiene" in note for note in report["counts"].get("notes", []))


def test_failing_producer_is_read_under_the_plants_own_prefix(tmp_path, monkeypatch):
    # tgft's signal-coverage failed every run on 2026-12-15 while the check hardcoded
    # 'mishe-producer-': a sibling must judge ITS OWN failed units (here tgft-), and must
    # not report the main plant's units as its own.
    fake = tmp_path / "fake-systemctl"
    fake.write_text("#!/bin/sh\nif [ \"$1\" = \"--user\" ]; then "
                    "echo 'mishe-producer-other.service loaded failed failed'; "
                    "echo 'tgft-producer-mine.service loaded failed failed'; exit 0; fi\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    monkeypatch.setenv("MISHE_SYSTEMCTL_BIN", str(fake))
    home, sigdir = site(tmp_path, {"healthy": register_entry()})
    (home / "plant.json").write_text(json.dumps({"prefix": "tgft"}))
    observed(sigdir, "healthy", seen=NOW - 60)
    code, report = mod.run(home, NOW, sigdir=sigdir)
    assert code == 2
    assert report["counts"]["failing_units"] == ["tgft-producer-mine.service"]


def test_gate_skip_lookup_filters_the_journal_by_the_named_unit(monkeypatch):
    # The whole journal was decoded for every stale signal (~3 s each on 2026-12-15, which
    # overran tgft's 120 s producer timeout with 91 stale signals). The lookup must ask
    # journalctl for the one unit it judges.
    seen = []

    class Done:
        returncode = 0
        stdout = "skipped because of an unmet condition check"

    def fake_run(argv, *a, **k):
        seen.append(argv)
        return Done()

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    assert mod._gate_skips("devto", 0, 10, "tgft") == 1
    assert seen[-1][-1] == "tgft-producer-devto.service"


def _routerai_decision(home, balance, observed_at=NOW - 60):
    (home / "engine").mkdir(exist_ok=True)
    (home / "engine" / "budget.json").write_text(json.dumps(
        {"routerai": {"decision": {"state": "FRESH", "balance": balance,
                                   "observed_at": observed_at}}}))


def test_unfunded_decision_rung_holds_the_system1_signal(tmp_path):
    # Producer hold: fresh reading below the RouterAI minimum is a deliberate hold, not a missed cadence.
    _routerai_decision(tmp_path, -0.0008)
    assert mod._held_by_unfunded_decision(Path(__file__).parent.parent, tmp_path, NOW) is True


def test_funded_decision_rung_does_not_hold_the_system1_signal(tmp_path):
    _routerai_decision(tmp_path, 5.0)
    assert mod._held_by_unfunded_decision(Path(__file__).parent.parent, tmp_path, NOW) is False


def test_missing_budget_never_counts_as_a_held_signal(tmp_path):
    # Broken or absent budget evidence keeps the stale signal RED (no silent hold).
    assert mod._held_by_unfunded_decision(Path(__file__).parent.parent, tmp_path, NOW) is False

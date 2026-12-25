import json
import pathlib
import sys

import pytest

from mishe_tauftauf import producers, signal_store as store

NOW = 7000.0
PY = sys.executable


@pytest.fixture
def home(tmp_path):
    store.register(tmp_path, "devto", max_age=900, subscribers=["pub"])
    return tmp_path


def test_exit_zero_is_green_and_nonzero_is_red_with_detail(home):
    assert producers.run(home, "devto", [PY, "-c", "print('fine')"], now=NOW, timeout=10) == 0
    assert store.read(home, "devto", now=NOW).value == "GREEN"
    assert producers.run(home, "devto", [PY, "-c", "import sys; print('stale feed'); sys.exit(2)"], now=NOW + 1, timeout=10) == 0
    sig = store.read(home, "devto", now=NOW + 1)
    assert sig.value == "RED"
    assert "stale feed" in sig.reason                       # the RED carries the check's own cause
    assert "stale feed" in (home / "signals" / "devto.detail").read_text()


def test_a_red_reason_is_collapsed_and_bounded(home):
    # A multi-line, indented cause reaches the signal as one bounded line, not as a bare "RED".
    script = "print('daylight curve:'); print('  bedroom: lamp step at 00:00'); import sys; sys.exit(2)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW, timeout=10) == 0
    reason = store.read(home, "devto", now=NOW).reason
    assert reason == "daylight curve: bedroom: lamp step at 00:00"


def test_a_long_red_reason_keeps_grouped_causes_and_stays_bounded(home):
    # wake-waste's grouped model summaries exceed the former 300-character signal cap.
    groups = "; ".join(f"model-{i}: 1 discarded wake (hard cap), role role-{i}, recovery cooled"
                        for i in range(8))
    reason = groups + "x" * (producers.REASON_MAX + 1 - len(groups))
    script = "import sys; sys.stdout.write(sys.argv[1]); sys.exit(2)"
    assert len(groups) > 300 and len(reason) > producers.REASON_MAX
    assert producers.run(home, "devto", [PY, "-c", script, reason], now=NOW, timeout=10) == 0
    stored = store.read(home, "devto", now=NOW).reason
    assert stored == reason[:producers.REASON_MAX]
    assert stored.startswith(groups)
    assert len(stored) == producers.REASON_MAX


def test_a_green_reading_carries_no_cause(home):
    assert producers.run(home, "devto", [PY, "-c", "print('fine')"], now=NOW, timeout=10) == 0
    assert store.read(home, "devto", now=NOW).reason == ""


def test_command_that_cannot_run_turns_the_last_green_unknown_and_fails(home):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", ["/nonexistent/check"], now=NOW + 5, timeout=10) == 2
    signal = store.read(home, "devto", now=NOW + 5)
    assert signal.state == "UNKNOWN" and signal.value is None      # a failed look never leaves GREEN standing
    assert "not run" in signal.reason


def test_timeout_is_a_failed_observation_not_red_and_not_green(home):
    assert producers.run(home, "devto", [PY, "-c", "import time; time.sleep(30)"], now=NOW, timeout=0.5) == 2
    assert store.read(home, "devto", now=NOW).state == "UNKNOWN"


def test_dispatch_producer_red_when_a_dispatch_is_open_too_long(tmp_path):
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    store.register(tmp_path, "dispatch", max_age=900, subscribers=["genome"])
    assert producers.dispatch(tmp_path, now=NOW, max_open=600) == ("GREEN", "")
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="docs", key="legacy-wake-docs-291776", state=UNKNOWN, detail="d"))
    path = tmp_path / "dispatch" / "docs.json"
    import os
    os.utime(path, (NOW - 1000, NOW - 1000))
    assert producers.dispatch(tmp_path, now=NOW, max_open=600)[0] == "RED"
    assert producers.dispatch(tmp_path, now=NOW - 900 + 1, max_open=600) == ("GREEN", "")


def test_dispatch_age_survives_a_reconcile_rewrite(tmp_path):
    # A reconcile rewrites the record (new detail, new mtime) but keeps the key, whose
    # timestamp dates the episode. Aging by mtime would read GREEN after every rewrite.
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    import os
    opened_ns = int((NOW - 5000) * 1e9)
    key = f"wake-trainer-{opened_ns}"
    store_ = DispatchStore(tmp_path / "dispatch")
    store_.write(DispatchRecord(role="trainer", key=key, state=UNKNOWN, detail="first"))
    path = tmp_path / "dispatch" / "trainer.json"
    os.utime(path, (NOW, NOW))                       # a reconcile just rewrote it
    value, reason = producers.dispatch(tmp_path, now=NOW, max_open=600)
    assert value == "RED"
    assert key in reason and "5000s" in reason       # the cause names the episode, not the rewrite


def test_dispatch_cause_says_whether_the_record_process_still_runs(tmp_path):
    # Past the bound, a live process is an engine-bound failure; a dead pid is a dead
    # run whose effect stays UNKNOWN until that role's next wake reconciles it. The
    # same RED must not read the same for both, or a resolver chases the wrong recovery.
    from mishe_tauftauf.core.interfaces import STARTED
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    opened_ns = int((NOW - 5000) * 1e9)
    key = f"wake-trainer-{opened_ns}"
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="trainer", key=key, state=STARTED, detail="", pid=4321))
    _, reason = producers.dispatch(tmp_path, now=NOW, max_open=600, alive=lambda pid: pid == 4321)
    assert "process still running" in reason
    _, reason = producers.dispatch(tmp_path, now=NOW, max_open=600, alive=lambda pid: False)
    assert "dead run" in reason and "reconciles" in reason



def test_dispatch_gives_a_live_reconcile_engine_its_own_bound(tmp_path):
    # A reconcile wake publishes its own pid while keeping the failed wake's key, so the
    # episode age includes the queue wait before it ran. A live engine that started after
    # the episode opened is judged from its own start; a hung engine, an unreadable start
    # or a dead run still age from the episode key.
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    opened_ns = int((NOW - 5000) * 1e9)
    key = f"wake-trainer-{opened_ns}"
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="trainer", key=key, state=UNKNOWN, detail="", pid=4321))
    alive = lambda pid: pid == 4321
    assert producers.dispatch(tmp_path, now=NOW, max_open=600, alive=alive,
                              started=lambda pid: NOW - 100) == ("GREEN", "")
    value, reason = producers.dispatch(tmp_path, now=NOW, max_open=600, alive=alive,
                                       started=lambda pid: NOW - 700)
    assert value == "RED" and "for 700s" in reason and "process still running" in reason
    value, reason = producers.dispatch(tmp_path, now=NOW, max_open=600, alive=alive,
                                       started=lambda pid: None)
    assert value == "RED" and "for 5000s" in reason
    value, reason = producers.dispatch(tmp_path, now=NOW, max_open=600, alive=alive,
                                       started=lambda pid: NOW - 6000)
    assert value == "RED" and "for 5000s" in reason


def test_dispatch_cause_does_not_credit_a_reused_pid_of_another_role(tmp_path):
    # A dead run leaves its engine pid in the record; the kernel may reuse it for an
    # unrelated process. Only a live wake engine of the record's role reads as its
    # worker; a reconcile engine keeps the old key but still carries the role.
    import os
    import subprocess
    import time
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    opened_ns = int((NOW - 5000) * 1e9)
    key = f"wake-trainer-{opened_ns}"
    store_ = DispatchStore(tmp_path / "dispatch")

    def holder(role):
        env = {**os.environ, "MISHE_ROLE": role, "MISHE_WAKE_KEY": f"wake-{role}-1"}
        proc = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"], env=env)
        wanted = f"MISHE_ROLE={role}".encode()
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                if wanted in pathlib.Path(f"/proc/{proc.pid}/environ").read_bytes().split(b"\0"):
                    return proc
            except OSError:
                pass
            time.sleep(0.02)
        proc.kill()
        proc.wait()
        raise AssertionError("helper process did not expose its environment")

    other = holder("steward")
    try:
        store_.write(DispatchRecord(role="trainer", key=key, state=UNKNOWN, detail="", pid=other.pid))
        _, reason = producers.dispatch(tmp_path, now=NOW, max_open=600)
        assert "dead run" in reason and "reconciles" in reason
    finally:
        other.terminate()
        other.wait(timeout=5)

    trainer = holder("trainer")
    try:
        store_.write(DispatchRecord(role="trainer", key=key, state=UNKNOWN, detail="", pid=trainer.pid))
        _, reason = producers.dispatch(tmp_path, now=NOW, max_open=600)
        assert "process still running" in reason
    finally:
        trainer.terminate()
        trainer.wait(timeout=5)


def test_dispatch_default_bound_is_the_engine_hard_cap_not_the_soft_timeout(tmp_path):
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    import os
    from mishe_tauftauf.engine_router import DEFAULT_HARD_TIMEOUT_S
    assert producers.dispatch_open_bound(tmp_path) == DEFAULT_HARD_TIMEOUT_S + producers.DISPATCH_OPEN_GRACE_S
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="docs", key="k", state=UNKNOWN, detail="d"))
    path = tmp_path / "dispatch" / "docs.json"
    # a productive wake open past its 1800 s soft timeout, inside the hard cap: not stuck
    os.utime(path, (NOW - 1900, NOW - 1900))
    assert producers.dispatch(tmp_path, now=NOW)[0] == "GREEN"
    # open past the hard cap plus grace: the engine bound failed, so it is stuck
    os.utime(path, (NOW - DEFAULT_HARD_TIMEOUT_S - producers.DISPATCH_OPEN_GRACE_S - 1,) * 2)
    assert producers.dispatch(tmp_path, now=NOW)[0] == "RED"


def test_dispatch_bound_is_the_soft_deadline_when_the_route_cap_is_below_it(tmp_path):
    # hard_cap() returns None when hard_timeout_s <= the soft deadline: the engine cuts at the soft
    # deadline, so an open record inside soft + grace is still healthy.
    from mishe_tauftauf import units
    import os
    (tmp_path / "engine").mkdir()
    (tmp_path / "engine" / "routes.json").write_text('{"version": 1, "hard_timeout_s": 600, "roles": {}}')
    bound = producers.dispatch_open_bound(tmp_path)
    assert bound == units.WAKE_TIMEOUT + producers.DISPATCH_OPEN_GRACE_S
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="docs", key="k", state=UNKNOWN, detail="d"))
    path = tmp_path / "dispatch" / "docs.json"
    os.utime(path, (NOW - 2000, NOW - 2000))
    assert producers.dispatch(tmp_path, now=NOW)[0] == "GREEN"
    os.utime(path, (NOW - bound - 1, NOW - bound - 1))
    assert producers.dispatch(tmp_path, now=NOW)[0] == "RED"


def test_dispatch_bound_uses_the_candidate_cap_not_the_site_global(tmp_path):
    # The site global hard_timeout_s (4200 live) is only an upper limit: every live candidate
    # carries 2100 and hard_cap() takes the min, so the real ceiling is 2100. Reading the global
    # made the bound 4500 s and let a dead run read "process still running" 35 min too long
    # (health wake 2026-12-25).
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    import json
    import os
    (tmp_path / "engine").mkdir()
    routes = {"version": 1, "hard_timeout_s": 4200,
              "roles": {"docs": [{"engine": "omp", "model": "m", "hard_timeout_s": 2100}]}}
    (tmp_path / "engine" / "routes.json").write_text(json.dumps(routes))
    bound = producers.dispatch_open_bound(tmp_path)
    assert bound == 2100 + producers.DISPATCH_OPEN_GRACE_S
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="docs", key="k", state=UNKNOWN, detail="d"))
    path = tmp_path / "dispatch" / "docs.json"
    os.utime(path, (NOW - 2401, NOW - 2401))
    assert producers.dispatch(tmp_path, now=NOW)[0] == "RED"
    os.utime(path, (NOW - 2400, NOW - 2400))
    assert producers.dispatch(tmp_path, now=NOW)[0] == "GREEN"


def test_blocked_starts_names_the_owner_of_a_stale_record(tmp_path):
    # A role that keeps failing to start (spent account) leaves its record open and blocks
    # every peer's start; the count comes from the wake-gate log, not from the record's age.
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    import json
    assert producers.blocked_starts(tmp_path, now=NOW) == ("GREEN", "")
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="trainer", key="wake-trainer-1", state=UNKNOWN, detail="quota"))
    log = tmp_path / "decision-log" / "wake-gate.jsonl"
    log.parent.mkdir()
    rows = [{"kind": "blocked", "role": "docs", "owner": "trainer", "ts": int(NOW - 60)},
            {"kind": "blocked", "role": "novice", "owner": "trainer", "ts": int(NOW - 30)},
            {"kind": "blocked", "role": "docs", "owner": "trainer", "ts": int(NOW - 3 * 3600)},  # old
            {"kind": "blocked", "role": "docs", "owner": "oracle", "ts": int(NOW - 10)},           # not open
            {"kind": "start", "role": "docs", "ts": int(NOW - 10)}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    value, reason = producers.blocked_starts(tmp_path, now=NOW)
    assert value == "RED" and "trainer" in reason and "2 peer wake start" in reason


def test_blocked_starts_is_unknown_without_the_log(tmp_path):
    from mishe_tauftauf.core.interfaces import UNKNOWN
    from mishe_tauftauf.core.state import DispatchRecord, DispatchStore
    DispatchStore(tmp_path / "dispatch").write(
        DispatchRecord(role="trainer", key="wake-trainer-1", state=UNKNOWN, detail="quota"))
    assert producers.blocked_starts(tmp_path, now=NOW)[0] == "UNKNOWN"


def test_load_registers_declared_signals_and_returns_units_producers(home):
    (home / "producers.json").write_text(
        '[{"name":"egress","command":["/bin/true"],"every":300,"signal":{"max_age":900,"subscribers":["health"]}}]')
    loaded = producers.load(home, python=PY)
    assert [p.name for p in loaded] == ["egress"]
    assert store.registry(home)["egress"]["max_age"] == 900
    assert store.registry(home)["egress"]["reoffer"] == producers.DECLARED_REOFFER_SECONDS
    assert loaded[0].command[:5] == [PY, "-m", "mishe_tauftauf", "--home", str(home)]


def test_load_without_register_leaves_the_registry_untouched(home):
    # The doctor reads the manifest to predict units; if it also registered, the watch lines it
    # predicts would change under it (2026-11-17: a duty registered without its unit installed).
    (home / "producers.json").write_text(
        '[{"name":"probe","command":["/bin/true"],"every":300,"signal":{"max_age":900,"subscribers":["genome"]}}]')
    loaded = producers.load(home, python=PY, register=False)
    assert [p.name for p in loaded] == ["probe"]
    assert "probe" not in store.registry(home)
    producers.load(home, python=PY)
    assert store.registry(home)["probe"]["subscribers"] == ["genome"]


def test_declared_command_runs_through_the_signal_run_adapter(home):
    (home / "producers.json").write_text(
        '[{"name":"egress","command":["/bin/true"],"every":300,"timeout":50,"signal":{"max_age":900,"subscribers":[]}}]')
    loaded = producers.load(home, python=PY)[0]
    assert loaded.command[5:9] == ["signal", "run", "egress", "--timeout"] and "--red-codes" in loaded.command and loaded.command[-2:] == ["--", "/bin/true"]
    # The 50 s check budget is not the unit's start budget: start, floor and tail get their own slack,
    # or a 30 s unit kills a check that finished in 3 s (2026-12-11 06:45-06:52Z).
    assert loaded.timeout == 50 + producers.UNIT_START_SLACK_S
    # The slack is the worst case of each overhead part, not a round number: a budget that covers
    # them only on a quiet host is what the timeout kill above proved inadequate.
    assert producers.UNIT_START_SLACK_S >= 10 + 4 + 16
    # The arm path after the check can wait for the start-ledger lock and the timer-replacement
    # lock, including its one bounded retry (added 2026-12-25, commit 9cf626edd); the unit budget
    # must cover those bounded waits or systemd cuts them (2026-12-11 burst: 94 of 108 killed
    # units had logged done total, stacks in wake._ledger_start / _ledger_update).
    assert producers.UNIT_START_SLACK_S >= (
        producers._wake.LEDGER_LOCK_WAIT_SECONDS + producers._arm.LOCK_WAIT_SECONDS
        + min(producers._arm.LOCK_RETRY_SECONDS, producers._arm.LOCK_WAIT_SECONDS))


def test_a_crash_or_unknown_exit_is_a_failed_observation_not_red(home):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    for code in (1, 3, 127):
        assert producers.run(home, "devto", [PY, "-c", f"import sys; sys.exit({code})"],
                             now=NOW + 5, timeout=10) == 2
        signal = store.read(home, "devto", now=NOW + 5)
        assert signal.state == "UNKNOWN" and f"check exit {code}" in signal.reason   # not GREEN, not RED
    assert store.read(home, "devto", now=NOW + 5000).state == "UNKNOWN"


def test_a_failed_look_is_unknown_and_a_later_real_green_recovers(home):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(1)"], now=NOW + 800, timeout=10) == 2
    assert store.read(home, "devto", now=NOW + 800).state == "UNKNOWN"
    assert producers.run(home, "devto", [PY, "-c", "pass"], now=NOW + 810, timeout=10) == 0
    assert store.read(home, "devto", now=NOW + 810).value == "GREEN"       # a real observation recovers it


def test_red_codes_are_declared_per_producer(home):
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(7)"], now=NOW, timeout=10,
                         red_codes=(7,)) == 0
    assert store.read(home, "devto", now=NOW).value == "RED"


def test_a_silent_red_records_why_it_is_red(home):
    # A check that exits its RED code without printing anything leaves no cause text; the
    # recorded reason must still say what happened, not read as "no cause recorded".
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(7)"], now=NOW, timeout=10,
                         red_codes=(7,)) == 0
    signal = store.read(home, "devto", now=NOW)
    assert signal.value == "RED" and signal.reason == "check exited 7 with no output"
    # The same silent RED again is the same cause, not a new edge.
    before = (home / "signals" / "devto.json").read_bytes()
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(7)"], now=NOW + 5, timeout=10,
                         red_codes=(7,)) == 0
    assert (home / "signals" / "devto.json").read_bytes() == before


def test_a_red_with_output_keeps_the_checks_own_reason(home):
    script = "print('weeds overgrown'); import sys; sys.exit(7)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW, timeout=10,
                         red_codes=(7,)) == 0
    signal = store.read(home, "devto", now=NOW)
    assert signal.value == "RED" and signal.reason == "weeds overgrown"


def test_declared_green_code_observes_green_and_the_unit_succeeds(home):
    # dispatch-wait AMBER (exit 1): a live state, not a fault. Before green_codes it failed the unit (exit 2),
    # and OnFailure raised the failed-service signal RED.
    script = "print('dispatch-wait AMBER'); import sys; sys.exit(1)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW, timeout=10, green_codes=(1,)) == 0
    assert store.read(home, "devto", now=NOW).value == "GREEN"
    assert (home / "signals" / "devto.detail").read_text().startswith("dispatch-wait AMBER")


def test_an_undeclared_exit_one_is_still_a_crash(home):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(1)"], now=NOW + 5, timeout=10,
                         green_codes=(3,)) == 2
    assert store.read(home, "devto", now=NOW + 5).state == "UNKNOWN"


def test_declared_unknown_code_succeeds_and_leaves_signal_to_age(home):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    before = (home / "signals" / "devto.json").read_bytes()
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(4)"], now=NOW + 5, timeout=10,
                         unknown_codes=(4,)) == 0
    assert (home / "signals" / "devto.json").read_bytes() == before
    assert (home / "signals" / "devto.declared-unknown").exists()
    assert store.read(home, "devto", now=NOW + 5000).state == "UNKNOWN"
    # An ordinary run clears the marker, so its detail is never treated as a declared-unknown cause.
    assert producers.run(home, "devto", [PY, "-c", "pass"], now=NOW + 5001, timeout=10) == 0
    assert not (home / "signals" / "devto.declared-unknown").exists()


def test_expiry_after_a_green_run_does_not_quote_its_output(home):
    # gpu-free, 2026-12-16: a guard trip skipped the producer after a GREEN run; the sweep quoted
    # "GREEN free 11903 MiB..." as the UNKNOWN reason. Pin the beat/detail to test time.
    import os
    assert producers.run(home, "devto", [PY, "-c", "print('GREEN free 11903 MiB at or above the 10240 MiB gate')"],
                         now=NOW, timeout=10) == 0
    for suffix in ("ran", "detail"):
        path = home / "signals" / f"devto.{suffix}"
        os.utime(path, ns=(int((NOW + 100) * 1e9), int((NOW + 100) * 1e9)))
    reading = store.read(home, "devto", now=NOW + 901)
    assert reading.state == "UNKNOWN"
    assert reading.reason.startswith("expired after 900s")
    assert store.expire(home, now=NOW + 901) == ["devto"]
    assert store.recorded(home, "devto")["reason"].startswith("expired after 900s")


def test_declared_unknown_on_an_expired_signal_records_the_checks_cause_once(home):
    # network-device-reach: the signal already expired to UNKNOWN, and the dossier must say why now, not the age.
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    store.expire(home, now=NOW + 5000)
    script = "print('per-device ping UNKNOWN (iMac not answering the LAN)'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW + 5001, timeout=10, unknown_codes=(4,)) == 0
    recorded = store.recorded(home, "devto")
    assert recorded["state"] == "UNKNOWN"
    assert recorded["reason"] == "per-device ping UNKNOWN (iMac not answering the LAN)"
    # The same cause on the next run is no edge: subscribers are not woken again.
    before = (home / "signals" / "devto.json").read_bytes()
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW + 5100, timeout=10, unknown_codes=(4,)) == 0
    assert (home / "signals" / "devto.json").read_bytes() == before


def test_a_check_that_records_its_own_unknown_cause_is_not_duplicated_by_the_runner(home):
    # checks/novice-unaided.py records its own UNKNOWN reason and also prints "UNKNOWN <name>: ...";
    # the runner used to store that labeled line as a second edge for the same stale round.
    import mishe_tauftauf
    src = str(pathlib.Path(mishe_tauftauf.__file__).resolve().parents[1])
    script = (
        "import sys, time\n"
        f"sys.path.insert(0, {src!r})\n"
        "from mishe_tauftauf import signal_store\n"
        "print('UNKNOWN devto: the cause is X')\n"
        "signal_store.observe_unknown(sys.argv[1], 'devto', now=time.time(),\n"
        "                             source='checks/demo.py', reason='the cause is X')\n"
        "sys.exit(3)\n"
    )
    assert producers.run(home, "devto", [PY, "-c", script, str(home)], now=NOW, timeout=10,
                         unknown_codes=(3,)) == 0
    edges = [json.loads(line) for line in (home / "signals" / "edges.jsonl").read_text().splitlines()]
    assert len(edges) == 1
    assert edges[0]["state"] == "UNKNOWN" and edges[0]["reason"] == "the cause is X"
    assert store.recorded(home, "devto")["source"] == "checks/demo.py"


def test_an_unknown_cause_whose_only_change_is_a_number_does_not_rewrite_the_signal(home):
    # household-phones reports age_s in its detail: a run every few minutes must not rewrite and wake subscribers.
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    store.expire(home, now=NOW + 5000)
    first = "print('phone note3 not current, age_s 44.2'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", first], now=NOW + 5001, timeout=10, unknown_codes=(4,)) == 0
    before = (home / "signals" / "devto.json").read_bytes()
    later = "print('phone note3 not current, age_s 351.9'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", later], now=NOW + 5300, timeout=10, unknown_codes=(4,)) == 0
    assert (home / "signals" / "devto.json").read_bytes() == before


def test_a_sign_flip_is_the_same_unknown_cause(home):
    # household-phones prints raw accelerometer values, so a sample's sign flips between runs.
    # The sign belongs to the number: otherwise a by-design UNKNOWN rewrites its signal on every
    # sample, wakes every subscriber, and no disposition of it can answer the current reading.
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    store.expire(home, now=NOW + 5000)
    first = "print('note3 accel [-0.1, 0.1, 10.2], age_s 44.2'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", first], now=NOW + 5001, timeout=10, unknown_codes=(4,)) == 0
    before = (home / "signals" / "devto.json").read_bytes()
    later = "print('note3 accel [0.0, 0.1, 10.3], age_s 48.7'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", later], now=NOW + 5300, timeout=10, unknown_codes=(4,)) == 0
    assert (home / "signals" / "devto.json").read_bytes() == before
    # A sign that is not in front of a number stays part of the cause.
    assert producers.cause_key("took -1 min") == producers.cause_key("took 2 min")
    assert producers.cause_key("x - y") != producers.cause_key("x - z")


def test_declared_unknown_code_logs_its_reason_to_the_journal(home, capsys):
    # A Mac-down camera exits 4 and writes its reason only to stdout; the journal must still carry it.
    script = "print('{\"reason_code\": \"mac_unreachable\"}'); import sys; sys.exit(4)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW, timeout=10, unknown_codes=(4,)) == 0
    err = capsys.readouterr().err
    assert "devto: unknown=4 detail=" in err and "mac_unreachable" in err


def test_declared_red_logs_its_cause_to_the_journal(home, capsys):
    # 2026-11-20: two rust-plan-progress RED exits left no edge and no journal cause. The wrapper
    # logged detail= only for UNKNOWN/crash exits, so a resolver woken later could not say why.
    script = "print('wall is 7207s old, past the 7200s bound'); import sys; sys.exit(2)"
    assert producers.run(home, "devto", [PY, "-c", script], now=NOW, timeout=10) == 0
    err = capsys.readouterr().err
    assert "devto: exit=2 detail=" in err and "past the 7200s bound" in err
    assert store.read(home, "devto", now=NOW).value == "RED"


def test_undeclared_code_stays_a_failure_even_with_unknown_codes_set(home):
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(1)"], now=NOW, timeout=10,
                         unknown_codes=(4,)) == 2

def test_externally_signalled_child_is_unknown_not_a_unit_failure(home, capsys):
    # 2026-12-16: devto-watch was SIGTERMed at 14 s (exit=-15, no output, no sender in
    # journal); the runner returned 2 and OnFailure minted failed-mishe-producer-devto-service
    # RED. An external kill with no output is UNKNOWN like a declared unknown code: the
    # signal records it, the unit succeeds, and the next timed run recovers. A self-kill
    # that prints its own cause stays a crash (output present).
    assert producers.run(home, "devto", [PY, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"], now=NOW, timeout=10) == 0
    assert store.read(home, "devto", now=NOW).state == "UNKNOWN"
    assert "exit=-15" in capsys.readouterr().err
    assert producers.run(home, "devto", [PY, "-c", "import os, signal, sys; print('boom', flush=True); os.kill(os.getpid(), signal.SIGTERM)"], now=NOW + 1, timeout=10) == 2


def test_load_passes_unknown_codes_to_the_adapter(home):
    (home / "producers.json").write_text(
        '[{"name":"phones","command":["/bin/true"],"every":120,"timeout":30,'
        '"unknown_codes":[4],"signal":{"max_age":300,"subscribers":[]}}]')
    cmd = producers.load(home, python=PY)[0].command
    assert cmd[cmd.index("--unknown-codes") + 1] == "4"


def test_ci_producer_maps_actions_results(tmp_path):
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    for state, expect in (("pass", "GREEN"), ("fail", "RED")):
        assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: {"state": state}) == expect
        assert store.read(tmp_path, "ci", now=NOW).value == expect


def test_ci_pending_reports_the_newest_finished_run_and_falls_back_when_none_finished(tmp_path):
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    producers.produce(tmp_path, "ci", now=NOW, read=lambda h: {"state": "fail"})
    assert store.read(tmp_path, "ci", now=NOW).value == "RED"
    def pending(h):                      # the newest commit's run is still going
        return {"state": "pending"}
    # The failing commit is already answered by a newer green run: while the newest commit's run is
    # still going the producer reports the finished result, not the superseded RED.
    assert producers.produce(tmp_path, "ci", now=NOW + 400, read=pending,
                             completed=lambda h: {"state": "pass"}) == "GREEN"
    assert store.read(tmp_path, "ci", now=NOW + 400).value == "GREEN"
    assert producers.produce(tmp_path, "ci", now=NOW + 800, read=pending,
                             completed=lambda h: {"state": "fail"}) == "RED"
    # Nothing on the branch has finished yet: keep the standing value fresh instead of expiring it.
    assert producers.produce(tmp_path, "ci", now=NOW + 1200, read=pending,
                             completed=lambda h: {"state": "pending"}) is None
    assert store.read(tmp_path, "ci", now=NOW + 1500).value == "RED"      # refreshed freshness: no expiry
    with pytest.raises(producers.ObservationFailed):
        producers.produce(tmp_path, "ci", now=NOW + 500, read=lambda h: {"state": "unknown"})
    assert store.read(tmp_path, "ci", now=NOW + 5000).state == "UNKNOWN"


def test_ci_pending_binds_the_real_reader_when_none_is_injected(tmp_path, monkeypatch):
    """The default must name ci_watch.read_completed; every other test injects one, which hid a
    TypeError('NoneType' object is not callable) on the live pending path (producer crashed 02:25Z)."""
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    from mishe_tauftauf import ci_watch
    monkeypatch.setattr(ci_watch, "read_completed", lambda home: {"state": "pass"})
    assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: {"state": "pending"}) == "GREEN"
    assert store.read(tmp_path, "ci", now=NOW).value == "GREEN"


def test_ci_red_names_the_run_so_the_woken_resolver_exports_no_second_lookup(tmp_path):
    # 2026-11-18: the ci RED that woke genome stored only "RED"; finding which commit failed took
    # `gh run list` and `gh run view --log-failed`. The reader already knew the run.
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    sha = "a" * 40
    failing = {"state": "fail", "sha": sha, "run": "44219315321", "url": "https://example/run/1"}
    assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: failing) == "RED"
    reason = store.read(tmp_path, "ci", now=NOW).reason
    assert store.read(tmp_path, "ci", now=NOW).value == "RED"
    assert "run 44219315321 fail" in reason and sha in reason and "https://example/run/1" in reason


def test_ci_green_carries_no_cause_and_a_pending_red_names_the_finished_run(tmp_path):
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    passing = {"state": "pass", "sha": "b" * 40, "run": "1", "url": "https://example/run/2"}
    assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: passing) == "GREEN"
    assert store.read(tmp_path, "ci", now=NOW).reason == ""
    finished = {"state": "fail", "sha": "c" * 40, "run": "2", "url": "none"}
    assert producers.produce(tmp_path, "ci", now=NOW + 10, read=lambda h: {"state": "pending"},
                             completed=lambda h: finished) == "RED"
    assert "run 2 fail" in store.read(tmp_path, "ci", now=NOW + 10).reason

    # A fallback GREEN (HEAD pending, newest finished run passed) also names its run, because
    # the word alone hides that the pass belongs to an older commit (2026-12-15: GREEN for
    # 2031b14b3 while nine newer commits had no verdict).
    newer = {"state": "pending", "sha": "d" * 40, "run": "44242178345", "url": "https://example/run/new"}
    assert producers.produce(tmp_path, "ci", now=NOW + 20, read=lambda h: newer,
                             completed=lambda h: passing) == "GREEN"
    reason = store.read(tmp_path, "ci", now=NOW + 20).reason
    assert "run 1 pass for " + "b" * 40 in reason
    assert "newer run 44242178345 for " + "d" * 40 + " is still going" in reason

def test_ci_red_for_the_last_finished_run_names_the_newer_run_still_going(tmp_path):
    # 2026-11-18: the RED that woke genome named 89f6b744 while d6603918 — the commit carrying the
    # repair — was already running, so the wake spent its first minutes proving the failure was
    # superseded. The reader knows the newer run; the cause now says so.
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    finished = {"state": "fail", "sha": "c" * 40, "run": "44241611729", "url": "https://example/run/old"}
    newer = {"state": "pending", "sha": "d" * 40, "run": "44242178345", "url": "https://example/run/new"}
    assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: newer,
                             completed=lambda h: finished) == "RED"
    reason = store.read(tmp_path, "ci", now=NOW).reason
    assert "44241611729 fail for " + "c" * 40 in reason
    assert "newer run 44242178345 for " + "d" * 40 + " is still going" in reason
    # A commit with no registered run yet says that instead of naming a run id it does not have.
    unregistered = {"state": "pending", "sha": "e" * 40, "run": "none"}
    producers.produce(tmp_path, "ci", now=NOW + 10, read=lambda h: unregistered,
                      completed=lambda h: finished)
    assert "newer commit " + "e" * 40 + " has no run registered yet" in store.read(
        tmp_path, "ci", now=NOW + 10).reason


def test_ci_unknown_failure_carries_the_reader_detail(tmp_path):
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    with pytest.raises(producers.ObservationFailed, match="CI state 'unknown': gh: rate limited"):
        producers.produce(tmp_path, "ci", now=NOW, read=lambda h: {"state": "unknown", "detail": "gh: rate limited"})


def test_tape_lock_is_green_when_free_and_red_when_held_throughout(tmp_path):
    import fcntl
    (tmp_path / "chat.log").write_text("")
    assert producers.tape_lock(tmp_path, now=NOW, attempts=2, pause=0.01) == "GREEN"
    with (tmp_path / ".seed.lock").open("a+") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        assert producers.tape_lock(tmp_path, now=NOW, attempts=3, pause=0.01) == "RED"


def test_a_check_that_cannot_start_or_times_out_journals_why(home, capsys):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", ["/nonexistent/check"], now=NOW + 1, timeout=10) == 2
    assert "devto: not run: EngineNotStarted" in capsys.readouterr().err
    assert producers.run(home, "devto", [PY, "-c", "import time; time.sleep(30)"], now=NOW + 2, timeout=0.5) == 2
    assert "devto: not run: EngineTimeout: exceeded 0.5s" in capsys.readouterr().err


def test_silent_cannot_tell_exit_says_it_had_no_output(home, capsys):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", [PY, "-c", "import sys; sys.exit(3)"], now=NOW + 1, timeout=10) == 2
    err = capsys.readouterr().err
    assert "devto: exit=3 detail=(no output on stdout or stderr)" in err
    assert "detail=b''" not in err


def test_cannot_tell_exit_journals_the_check_output(home, capsys):
    producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10)
    assert producers.run(home, "devto", [PY, "-c", "import sys; print('guard row X'); sys.exit(3)"],
                         now=NOW + 1, timeout=10) == 2
    assert "exit=3" in capsys.readouterr().err


def test_delivery_requests_duty_is_green_idle_and_red_for_standing_faults(tmp_path):
    import json
    from mishe_tauftauf import delivery_requests as dr
    assert producers.delivery_requests(tmp_path, now=NOW) == "GREEN"
    rows = tmp_path / "work/delivery-requests"
    rows.mkdir(parents=True)
    (rows / "done.json").write_text(json.dumps({"state": "delivered", "error": ""}))
    assert producers.delivery_requests(tmp_path, now=NOW) == "GREEN"
    (rows / "stuck.json").write_text(json.dumps({"state": "UNKNOWN", "error": "effect unknown"}))
    assert dr.standing_problem(tmp_path, NOW) == "effect unknown"
    assert producers.delivery_requests(tmp_path, now=NOW) == "RED"
    (rows / "stuck.json").unlink()
    (tmp_path / "work/delivery-admission.json").write_text(json.dumps({"id": "x", "pid": 2**30, "at": NOW - 3600}))
    assert "dead owner" in dr.standing_problem(tmp_path, NOW)
    assert producers.delivery_requests(tmp_path, now=NOW) == "RED"


def test_every_run_journals_its_start_end_elapsed_and_outcome(home, capsys):
    import re
    assert producers.run(home, "devto", [PY, "-c", "pass"], now=NOW, timeout=10) == 0
    assert producers.run(home, "devto", [PY, "-c", "import time; time.sleep(30)"], now=NOW + 1, timeout=0.5) == 2
    err = capsys.readouterr().err
    ok, timed_out = re.findall(r"mishe: devto: ran (.*)", err)
    assert "outcome=exit=0" in ok and "limit=10s" in ok
    assert "outcome=EngineTimeout" in timed_out and "limit=0.5s" in timed_out
    assert re.search(r"start=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ end=\S+ elapsed=\d+\.\ds", timed_out)
    assert "devto: not run: EngineTimeout: exceeded 0.5s" in err


def test_builtin_producer_restores_and_guards_its_floor(monkeypatch, tmp_path):
    """The produce path must restore the drop-in's 1G like signal run, and keep it across a reload.

    2026-11-18: `mishe-producer-delivery-requests.service` (a builtin via `produce`) ran its whole
    5 s at memory.high=1G because the guard was only wired into `run`; `wake-memory-floor` went RED.
    """
    import json
    import time
    from mishe_tauftauf import wake_memory

    store.register(tmp_path, "delivery-requests", max_age=900)

    floor = wake_memory.WAKE_MEMORY_HIGH_BYTES
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    (cgroup / "memory.high").write_text("1073741824", encoding="utf-8")
    (cgroup / "memory.max").write_text("max", encoding="utf-8")
    monkeypatch.setattr(wake_memory, "memory_high_path", lambda unit: cgroup)
    monkeypatch.setattr(wake_memory, "running_unit_name",
                        lambda: "mishe-producer-delivery-requests.service")

    def reloading_builtin(home, *, now):
        # A daemon-reload shadows the floor again after the start-time restore, mid-builtin.
        time.sleep(0.1)
        (cgroup / "memory.high").write_text("1073741824", encoding="utf-8")
        time.sleep(2.5)                       # longer than the guard's 2 s poll
        return "GREEN"

    monkeypatch.setitem(producers.BUILTIN, "delivery-requests", reloading_builtin)
    assert producers.produce(tmp_path, "delivery-requests", now=NOW) == "GREEN"

    record = json.loads((tmp_path / "signals" / "delivery-requests.memory.json").read_text())
    assert record["before"] == 1073741824
    assert record["after"] >= floor
    assert record["applied"] is True
    assert record["guard"]["unit"] == "mishe-producer-delivery-requests.service"
    assert record["guard"]["reverts"] >= 1
    assert record["guard"]["repaired"] >= 1
    assert record["guard"]["failed"] == 0
    assert int((cgroup / "memory.high").read_text()) >= floor


def test_a_green_run_that_explains_a_skip_leaves_its_reason_in_the_journal(home, capsys):
    # A cadence that skips on a GREEN exit writes its reason only to the detail file, which the next run overwrites.
    assert producers.run(home, "devto", [PY, "-c", "print('pin is HEAD: nothing to do')"], now=NOW, timeout=10) == 0
    err = capsys.readouterr().err
    assert "devto: exit=0 pin is HEAD: nothing to do" in err


def test_ci_red_reason_names_the_failed_check_from_the_reader(tmp_path, monkeypatch):
    store.register(tmp_path, "ci", max_age=900, subscribers=["genome"])
    from mishe_tauftauf import ci_watch
    monkeypatch.setattr(ci_watch, "failed_step", lambda reading: "core (3.12): Lint and type ratchets")
    sha = "a" * 40
    failing = {"state": "fail", "sha": sha, "run": "42", "url": "https://example/run/42",
               "repository": "o/r"}
    assert producers.produce(tmp_path, "ci", now=NOW, read=lambda h: failing) == "RED"
    reason = store.read(tmp_path, "ci", now=NOW).reason
    assert "failing check: core (3.12): Lint and type ratchets" in reason


def test_run_prints_done_line_after_the_tail(home, capsys):
    # The "ran" line precedes the tail; the done line is what lets a journal reader measure that tail.
    producers.run(home, "devto", [PY, "-c", "print('fine')"], now=NOW, timeout=10)
    err = capsys.readouterr().err
    ran_at = err.index("ran start=")
    done_at = err.index("devto: done total=")
    assert ran_at < done_at
    assert " at=" in err[done_at:]

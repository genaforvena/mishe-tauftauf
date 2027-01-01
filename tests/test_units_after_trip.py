"""Drill for checks/units-after-trip.py: the post-trip state goes RED, one bounded start, then GREEN.

Simulated, not live: a fake systemctl/journalctl stands in for the host, so no real unit is stopped or started.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "checks" / "units-after-trip.py"


def _load():
    spec = importlib.util.spec_from_file_location("units_after_trip", CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Result:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


class _PostTripHost:
    """One harmless enabled unit dead after an unmet-condition skip, plus host-guard stopped by design."""

    def __init__(self):
        self.active = False
        self.calls = []

    def run(self, args):
        self.calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-drill-probe.service enabled enabled\nmishe-host-guard.service enabled enabled\n")
        if args[:1] == ["show"] and args[1] == "mishe-drill-probe.service":
            state = "active" if self.active else "inactive"
            return _Result(f"ActiveState={state}\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["show"]:
            return _Result("ActiveState=inactive\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["start"]:
            self.active = True
        return _Result()

    def runj(self, args):
        return _Result("Stopped drill\nunit skipped because of an unmet condition check (ConditionPathExists=!tripped)\n")


def test_dead_after_trip_goes_red_then_one_start_then_green():
    mod = _load()
    host = _PostTripHost()
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 2 and lines[0] == "dead after trip: 1"
    assert not any(call[:1] == ["start"] for call in host.calls), "no start inside the grace period"

    code, lines, state = mod.evaluate(state, now=1130.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 2 and "started once (exit 0)" in lines[1]
    assert sum(call[:1] == ["start"] for call in host.calls) == 1

    host.active = True
    code, lines, state = mod.evaluate(state, now=1200.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}


def test_latch_present_is_green_and_clears_episodes():
    mod = _load()
    host = _PostTripHost()
    code, lines, state = mod.evaluate({"mishe-drill-probe.service": {"dead_since": 1.0, "started": True}},
                                      now=1300.0, latch_present=True, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}
    assert not any(call[:1] == ["start"] for call in host.calls)


def test_failure_after_a_start_does_not_repeat_the_start():
    """A later unit that raises must not erase the started flag of an earlier unit (the defect of -2)."""
    mod = _load()

    class _TwoUnits(_PostTripHost):
        def __init__(self):
            super().__init__()
            self.fail_second = True

        def run(self, args):
            if args[:1] == ["list-unit-files"]:
                return _Result("mishe-drill-probe.service enabled enabled\n"
                               "mishe-drill-second.service enabled enabled\n")
            if args[:1] == ["show"] and args[1] == "mishe-drill-second.service":
                if self.fail_second:
                    raise RuntimeError("show mishe-drill-second.service failed: transient")
                return _Result("ActiveState=inactive\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
            return super().run(args)

    host = _TwoUnits()
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 3, "the unreadable second unit makes the run undecidable"
    assert state["mishe-drill-probe.service"]["started"] is True, "the first unit's start is recorded"
    assert sum(call[:1] == ["start"] for call in host.calls) == 1

    host.fail_second = False
    host.active = False  # the unit is dead again: only the recorded started flag can stop a second start
    code, lines, state = mod.evaluate(state, now=1100.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert sum(call[:1] == ["start"] and call[1] == "mishe-drill-probe.service" for call in host.calls) == 1, \
        "the next run must not start the same unit again"


def test_undecodable_journal_line_does_not_drop_an_earlier_start():
    """A ValueError (UnicodeDecodeError) from one unit's journal read is an unknown for that unit, not a crash."""
    mod = _load()

    class _BadJournalSecond(_PostTripHost):
        def run(self, args):
            if args[:1] == ["list-unit-files"]:
                return _Result("mishe-drill-probe.service enabled enabled\n"
                               "mishe-drill-second.service enabled enabled\n")
            if args[:1] == ["show"] and args[1] == "mishe-drill-second.service":
                return _Result("ActiveState=inactive\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
            return super().run(args)

        def runj(self, args):
            if args[-1:] == ["mishe-drill-second.service"] or "mishe-drill-second.service" in args:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            return super().runj(args)

    host = _BadJournalSecond()
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 3, "the unreadable second unit is UNKNOWN, not a traceback"
    assert state["mishe-drill-probe.service"]["started"] is True, "the first unit's start survives the ValueError"
    assert sum(call[:1] == ["start"] for call in host.calls) == 1


def test_raising_start_still_counts_as_the_one_start():
    mod = _load()

    class _StartRaises(_PostTripHost):
        def run(self, args):
            if args[:1] == ["start"]:
                self.calls.append(list(args))
                raise OSError("systemctl timed out")
            return super().run(args)

    host = _StartRaises()
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 3 and state["mishe-drill-probe.service"]["started"] is True
    code, lines, state = mod.evaluate(state, now=1200.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert sum(call[:1] == ["start"] for call in host.calls) == 1


def test_deliberately_stopped_unit_is_not_started():
    mod = _load()

    class _Stopped(_PostTripHost):
        def runj(self, args):
            if args[1] == "mishe-host-guard.service":
                return _Result("unit skipped because of an unmet condition check (ConditionPathExists=!tripped)\n")
            return _Result("Stopped drill\n")

    host = _Stopped()
    code, lines, state = mod.evaluate({}, now=5000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 0 and not any(call[:1] == ["start"] for call in host.calls)


def test_enabled_audio_listener_is_revived_once_after_a_trip_then_goes_green():
    mod = _load()
    assert "mishe-audio-listener.service" not in mod.DELIBERATE

    class _ListenerHost(_PostTripHost):
        def run(self, args):
            if args[:1] == ["list-unit-files"]:
                return _Result("mishe-audio-listener.service enabled enabled\n")
            if args[:1] == ["show"]:
                state = "active" if self.active else "inactive"
                return _Result(f"ActiveState={state}\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
            return super().run(args)

    host = _ListenerHost()
    code, lines, state = mod.evaluate({}, now=5000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 2 and lines[0] == "dead after trip: 1"
    assert not any(call[:1] == ["start"] for call in host.calls)

    code, lines, state = mod.evaluate(state, now=5121.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 2 and "started once (exit 0)" in lines[1]
    assert ["start", "mishe-audio-listener.service"] in host.calls

    code, lines, state = mod.evaluate(state, now=5200.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}


def test_stopped_audio_listener_without_a_trip_skip_is_not_revived():
    mod = _load()

    class _StoppedListener(_PostTripHost):
        def run(self, args):
            if args[:1] == ["list-unit-files"]:
                return _Result("mishe-audio-listener.service enabled enabled\n")
            return super().run(args)

        def runj(self, args):
            return _Result("Stopped mishe-audio-listener by operator\n")

    host = _StoppedListener()
    code, lines, state = mod.evaluate({}, now=5000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 0 and state == {}
    assert not any(call[:1] == ["start"] for call in host.calls)


def test_failed_state_save_before_a_start_reports_unknown_and_starts_nothing(tmp_path, monkeypatch, capsys):
    mod = _load()
    host = _PostTripHost()
    monkeypatch.setattr(mod, "run_systemctl", host.run)
    monkeypatch.setattr(mod, "run_journal", host.runj)
    monkeypatch.setattr(mod, "LATCH", tmp_path / "no-latch")

    def _save_fails(path, state):
        raise OSError("disk full")

    monkeypatch.setattr(mod, "save_state", _save_fails)
    code = mod.main(["--home", str(tmp_path), "--act", "--grace", "0"])
    out = capsys.readouterr().out
    assert code == 3
    assert "cannot save state" in out
    # The started flag cannot be recorded, so no start happens (no start without a recorded flag).
    assert sum(call[:1] == ["start"] for call in host.calls) == 0


def test_unrelated_unmet_condition_is_not_a_trip_and_is_not_started():
    # A skip for some other condition (a device gate) is not a containment effect: not RED, never started.
    mod = _load()
    host = _PostTripHost()
    host.runj = lambda args: _Result("Stopped drill\nunit skipped because of an unmet condition check "
                                     "(ConditionPathExists=/dev/example-device)\n")
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=0)
    assert code == 0 and lines == ["dead after trip: 0"] and state == {}
    assert not any(call[:1] == ["start"] for call in host.calls)


def _generic_skip_host(*, kill_at=None):
    calls = []
    active = {"up": False}

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-drill-probe.service enabled enabled\n")
        if args[:1] == ["show"]:
            state = "active" if active["up"] else "inactive"
            return _Result(f"ActiveState={state}\nResult=success\nRestart=always\nSlice=mishe-plants.slice\nSlices=\n")
        if args[:1] == ["start"]:
            active["up"] = True
        return _Result()

    def runj(args):
        if "short-unix" in args:
            if kill_at is None:
                return _Result("1700000100 host systemd[1]: Started mishe-drill-probe.service.\n")
            return _Result(f"{kill_at} host systemd[1]: mishe-drill-probe.service: Main process exited, "
                           f"code=killed, status=9/KILL\n")
        return _Result("Starting mishe-drill-probe.service...\n"
                       "mishe-drill-probe.service: Skipped due to 'exec-condition'.\n"
                       "Condition check resulted in mishe-drill-probe.service - Probe being skipped.\n")

    return calls, run, runj


def test_generic_condition_skip_after_trip_kill_is_red_then_started_once():
    # 2026-12-16 19:56Z: systemd printed the generic "Condition check resulted in ... being skipped."
    # form for latch-skipped units, so last_event_is_skip() missed the audio listener, Note3 sampler
    # and unit-PSI sampler. A 9/KILL inside a recorded trip sweep window corroborates the latch.
    mod = _load()
    calls, run, runj = _generic_skip_host(kill_at=995.0)
    code, lines, state = mod.evaluate({}, now=2000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=[1000.0])
    assert code == 2 and lines[0] == "dead after trip: 1"
    assert "started once (exit 0)" in lines[1]
    assert sum(c[:1] == ["start"] for c in calls) == 1


def test_generic_condition_skip_without_trip_kill_is_not_a_trip_and_not_started():
    # The generic wording is also printed for device/consent conditions; without a kill inside a
    # recorded trip sweep window it is not proof of the containment latch.
    mod = _load()
    calls, run, runj = _generic_skip_host(kill_at=900.0)
    code, lines, state = mod.evaluate({}, now=2000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=[1000.0])
    assert code == 0 and lines == ["dead after trip: 0"] and state == {}
    assert not any(c[:1] == ["start"] for c in calls)

    calls, run, runj = _generic_skip_host(kill_at=995.0)
    code, lines, state = mod.evaluate({}, now=2000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=())
    assert code == 0 and state == {}
    assert not any(c[:1] == ["start"] for c in calls)


def test_stopped_after_trip_kill_with_signal_result_is_red_then_started_once():
    # 2026-12-16 19:41Z: the guard's stop transaction settled the killed android-body services to
    # inactive/Result=signal with "Stopped" as the last event; no skip line and no restart.
    mod = _load()

    def host(*, kill_at, result="signal", later_start=False):
        calls = []
        active = {"up": False}

        def run(args):
            calls.append(list(args))
            if args[:1] == ["list-unit-files"]:
                return _Result("android-body-usb.service enabled enabled\n")
            if args[:1] == ["show"]:
                state = "active" if active["up"] else "inactive"
                return _Result(f"ActiveState={state}\nResult={result}\nRestart=on-failure\n"
                               f"Slice=mishe-plants.slice\n")
            if args[:1] == ["start"]:
                active["up"] = True
            return _Result()

        def runj(args):
            if "short-unix" in args:
                lines = f"{kill_at} host systemd[1145]: android-body-usb.service: Main process exited, "
                lines += "code=killed, status=9/KILL\n"
                if later_start:
                    lines += f"{kill_at + 5} host systemd[1145]: Started android-body-usb.service.\n"
                return _Result(lines)
            return _Result("Stopped android-body-usb.service - Android Body Note3 USB loopback transport.\n")

        return calls, run, runj

    calls, run, runj = host(kill_at=995.0)
    code, lines, state = mod.evaluate({}, now=2000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=[1000.0])
    assert code == 2 and lines[0] == "dead after trip: 1"
    assert "started once (exit 0)" in lines[1]
    assert sum(c[:1] == ["start"] for c in calls) == 1

    # Counterexamples: an old kill outside the trip window, a later start, or a clean stop are not trip deaths.
    for kwargs in ({"kill_at": 900.0}, {"kill_at": 995.0, "later_start": True},
                   {"kill_at": 995.0, "result": "success"}):
        calls, run, runj = host(**kwargs)
        code, lines, state = mod.evaluate({}, now=2000.0, latch_present=False, run=run, runj=runj,
                                          act=True, grace=0, trip_stamps=[1000.0])
        assert code == 0 and state == {}, kwargs
        assert not any(c[:1] == ["start"] for c in calls)


def test_started_flag_is_persisted_before_the_start_call():
    mod = _load()
    host = _PostTripHost()
    order = []
    def persist(st):
        order.append(("persist", st["mishe-drill-probe.service"]["started"]))
    def run(args):
        if args[:1] == ["start"]:
            order.append(("start",))
        return host.run(args)
    mod.evaluate({"mishe-drill-probe.service": {"dead_since": 1.0, "started": False}}, now=1300.0,
                 latch_present=False, run=run, runj=host.runj, act=True, grace=120, persist=persist)
    assert order == [("persist", True), ("start",)]


def test_failed_persist_skips_the_start():
    mod = _load()
    host = _PostTripHost()
    def persist(st):
        raise OSError("disk full")
    code, lines, state = mod.evaluate({"mishe-drill-probe.service": {"dead_since": 1.0, "started": False}},
                                      now=1300.0, latch_present=False, run=host.run, runj=host.runj,
                                      act=True, grace=120, persist=persist)
    assert not any(call[:1] == ["start"] for call in host.calls)
    assert state["mishe-drill-probe.service"]["started"] is False
    assert "not started: state not saved" in lines[-1]


def test_intermediate_save_keeps_unvisited_units_started_flags():
    # Unit A is started first; unit B was started on an earlier run and is visited after A. A kill right after A's
    # save must not forget B's started flag (otherwise the next run would start B again).
    mod = _load()
    saved = []
    def run(args):
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-a.service enabled enabled\nmishe-b.service enabled enabled\n")
        if args[:1] == ["show"]:
            return _Result("ActiveState=inactive\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        return _Result()
    def runj(args):
        return _Result("unit skipped because of an unmet condition check (ConditionPathExists=!tripped)\n")
    def persist(st):
        saved.append(dict(st))
    prior = {"mishe-a.service": {"dead_since": 1.0, "started": False},
             "mishe-b.service": {"dead_since": 1.0, "started": True, "started_at": 500.0}}
    mod.evaluate(prior, now=1300.0, latch_present=False, run=run, runj=runj, act=True, grace=120, persist=persist)
    assert saved[0]["mishe-b.service"]["started"] is True
    assert saved[0]["mishe-a.service"]["started"] is True


def test_enabled_unit_with_no_unit_file_is_red_and_never_started():
    # 2026-12-10 02:27Z: 152 generated units vanished from the unit dir; every wake start was
    # refused for ~10 min and only a journal line said so. An enabled unit systemd cannot load
    # has ActiveState=inactive, so the dead-after-trip branch alone never reported it.
    mod = _load()
    started = []

    def run(args):
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-gone.service enabled enabled\nmishe-ok.service enabled enabled\n")
        if args[:1] == ["show"] and args[1] == "mishe-gone.service":
            return _Result("LoadState=not-found\nActiveState=inactive\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["show"]:
            return _Result("LoadState=loaded\nActiveState=active\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["start"]:
            started.append(args[1])
        return _Result()

    def runj(args):
        return _Result("")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 2
    assert lines[0] == "enabled units systemd cannot load: 1"
    assert any("mishe-gone.service" in line and "mishe sync" in line for line in lines[1:])
    assert started == [], "a start cannot succeed before a sync; it must not be attempted"
    assert state == {}


def test_unloadable_units_are_green_again_after_they_load():
    mod = _load()
    listed = {"gone": True}

    def run(args):
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-gone.service enabled enabled\n")
        if args[:1] == ["show"]:
            load = "not-found" if listed["gone"] else "loaded"
            return _Result(f"LoadState={load}\nActiveState=active\nResult=success\nRestart=always\nSlice=mishe-plants.slice\n")
        return _Result()

    code, _, _ = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=lambda a: _Result(""),
                              act=True, grace=120)
    assert code == 2
    listed["gone"] = False
    code, _, _ = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=lambda a: _Result(""),
                              act=True, grace=120)
    assert code == 0


def test_start_limit_unit_killed_by_the_trip_sweep_is_red_then_reset_and_started_once():
    # 2026-12-13 02:05Z: the containment trip's kill sweep took light-cycle-monitor's restarts
    # down within a second each (Started -> KILL x6), it hit the start limit, stayed failed,
    # and its OnFailure report was latch-skipped. It is not mishe-* and its ActiveState is
    # failed, so the name-pattern/inactive watch never saw it. RED now, one reset+start.
    mod = _load()
    calls = []
    active = {"up": False}

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("light-cycle-monitor.service enabled enabled\n")
        if args[:1] == ["show"]:
            state = "active" if active["up"] else "failed"
            result = "success" if active["up"] else "start-limit-hit"
            return _Result(f"ActiveState={state}\nResult={result}\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["start"]:
            active["up"] = True
        return _Result()

    def runj(args):
        lines = []
        for n in range(1, 7):
            lines.append("Started light-cycle-monitor.service - drill")
            lines.append("light-cycle-monitor.service: Main process exited, code=killed, status=9/KILL")
            lines.append(f"light-cycle-monitor.service: Scheduled restart job, restart counter is at {n}.")
        lines.append("light-cycle-monitor.service: Start request repeated too quickly.")
        return _Result("\n".join(lines) + "\n")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 2 and lines[0] == "dead after trip: 1" and "light-cycle-monitor.service" in lines[1]
    assert not any(c[:1] in (["start"], ["reset-failed"]) for c in calls), "no revival inside the grace period"

    code, lines, state = mod.evaluate(state, now=1130.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 2 and "reset-failed exit 0; started once (exit 0)" in lines[1]
    assert [c[:1] for c in calls if c[:1] in (["reset-failed"], ["start"])] == [["reset-failed"], ["start"]]

    code, lines, state = mod.evaluate(state, now=1200.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}


def test_sweep_unit_with_result_signal_but_refused_start_is_red_then_reset_and_started_once():
    # 2026-12-23 03:17-03:20Z: the containment trip's sweep killed light-cycle-monitor's six
    # restarts, the seventh start was refused ("Start request repeated too quickly"), and systemd
    # kept the killed run's Result=signal. The check only consulted the sweep evidence when Result
    # was start-limit-hit, so the unit stayed failed 70 min until a mind reset it. RED, one
    # reset-failed + start, driven by the refusal line rather than Result.
    mod = _load()
    calls = []
    active = {"up": False}

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("light-cycle-monitor.service enabled enabled\n")
        if args[:1] == ["show"]:
            state = "active" if active["up"] else "failed"
            result = "success" if active["up"] else "signal"
            return _Result(f"ActiveState={state}\nResult={result}\nRestart=always\nSlice=mishe-plants.slice\n")
        if args[:1] == ["start"]:
            active["up"] = True
        return _Result()

    def runj(args):
        lines = []
        for n in range(1, 7):
            lines.append("Started light-cycle-monitor.service - drill")
            lines.append("light-cycle-monitor.service: Main process exited, code=killed, status=9/KILL")
            lines.append(f"light-cycle-monitor.service: Scheduled restart job, restart counter is at {n}.")
        lines.append("light-cycle-monitor.service: Start request repeated too quickly.")
        lines.append("light-cycle-monitor.service: Failed with result 'signal'.")
        return _Result("\n".join(lines) + "\n")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0)
    assert code == 2 and lines[0] == "dead after trip: 1" and "light-cycle-monitor.service" in lines[1]
    assert "reset-failed exit 0; started once (exit 0)" in lines[1]
    assert [c[:1] for c in calls if c[:1] in (["reset-failed"], ["start"])] == [["reset-failed"], ["start"]]


def test_repeated_kills_without_a_start_refusal_are_not_revived():
    # An OOM or crash loop also shows Started -> KILL repeats; only systemd's start-limit refusal
    # is the trip-sweep shape (the unit cannot restart until reset-failed), so this stays untouched.
    mod = _load()
    calls = []

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-drill-loop.service enabled enabled\n")
        if args[:1] == ["show"]:
            return _Result("ActiveState=failed\nResult=signal\nRestart=always\nSlice=mishe-plants.slice\n")
        return _Result()

    def runj(args):
        lines = []
        for n in range(1, 5):
            lines.append("Started mishe-drill-loop.service - drill")
            lines.append("mishe-drill-loop.service: Main process exited, code=killed, status=9/KILL")
            lines.append(f"mishe-drill-loop.service: Scheduled restart job, restart counter is at {n}.")
        return _Result("\n".join(lines) + "\n")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0)
    assert code == 0 and state == {}
    assert not any(c[:1] in (["start"], ["reset-failed"]) for c in calls)

def test_android_slice_unit_dead_after_trip_is_red_then_started_once():
    # 2026-12-14 02:13Z boot: the guard latched before the user manager started, so
    # mishe-note3-sampler (Slice=mishe-plants-android.slice) was condition-skipped and
    # stayed dead 28 min. The slice gate tested "mishe-plants.slice" as a substring of
    # the slice name, which is False for mishe-plants-android.slice, so the detector
    # reported GREEN while the sampler was down. Membership is by subtree, not substring.
    mod = _load()
    calls = []
    active = {"up": False}

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-note3-sampler.service enabled enabled\n")
        if args[:1] == ["show"]:
            state = "active" if active["up"] else "inactive"
            # Slices is empty on this host for these units; Slice alone must carry it.
            return _Result(f"ActiveState={state}\nResult=success\nRestart=always\nSlice=mishe-plants-android.slice\nSlices=\n")
        if args[:1] == ["start"]:
            active["up"] = True
        return _Result()

    def runj(args):
        return _Result("mishe-note3-sampler.service was skipped because of an unmet condition check "
                       "(ConditionPathExists=!/var/lib/mishe-containment/tripped).\n")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 2 and lines[0] == "dead after trip: 1" and "mishe-note3-sampler.service" in lines[1]
    assert not any(c[:1] == ["start"] for c in calls), "no start inside the grace period"

    code, lines, state = mod.evaluate(state, now=1130.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 2 and "started once (exit 0)" in lines[1]
    assert sum(c[:1] == ["start"] for c in calls) == 1

    code, lines, state = mod.evaluate(state, now=1200.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}


def test_unrelated_slice_unit_dead_after_trip_is_not_started():
    # The descendant match must not widen into other plants' slices: gk-plants.slice
    # units are condition-skipped by the same latch at boot but are not in a stopped
    # subtree, so they stay this detector's non-goal.
    mod = _load()
    calls = []

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("gk-bot.service enabled enabled\n")
        if args[:1] == ["show"]:
            return _Result("ActiveState=inactive\nResult=success\nRestart=always\nSlice=gk-plants.slice\n")
        return _Result()

    def runj(args):
        return _Result("gk-bot.service was skipped because of an unmet condition check "
                       "(ConditionPathExists=!/var/lib/mishe-containment/tripped).\n")

    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120)
    assert code == 0 and state == {}
    assert not any(c[:1] == ["start"] for c in calls)


def test_latest_trip_names_the_newest_archive_reason(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-100.json").write_text(json.dumps({"at": 100.0, "reason": "cgroup OOM"}))
    (tmp_path / "tripped-900.json").write_text(json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    assert mod.latest_trip(tmp_path, 1000.0) == "latest containment trip 1.7 min ago: external sentinel missing/stale/failed"


def test_latest_trip_prefers_the_live_latch_and_skips_malformed(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(json.dumps({"at": 900.0, "reason": "old"}))
    (tmp_path / "tripped-broken.json").write_text("{not json")
    (tmp_path / "tripped").write_text(json.dumps({"at": 990.0, "reason": "sentinel started/restarted: explicit rearm required"}))
    assert mod.latest_trip(tmp_path, 1000.0) == "latest containment trip 0.2 min ago: sentinel started/restarted: explicit rearm required"


def test_latest_trip_is_none_without_records_and_never_future(tmp_path):
    import json
    mod = _load()
    assert mod.latest_trip(tmp_path, 1000.0) is None
    (tmp_path / "emergency").write_text(json.dumps({"at": 1200.0, "reason": "transition lock wedged"}))
    assert mod.latest_trip(tmp_path, 1000.0) is None, "a future stamp is not evidence of a past trip"


class _FakeSystemJournal:
    """System journal reader for the check unit window and the coverage probe.

    ``coverage_line`` is what the newest-entry probe prints: a ``short-unix`` line inside the
    window (the journal covers it), a line from before the window (nothing was rotated away,
    the window is just quiet) or nothing at all (rotated past the window).
    """

    def __init__(self, timeout_lines=(), coverage_line="500.0 host journal line\n", returncode=0):
        self.timeout_lines = list(timeout_lines)
        self.coverage_line = coverage_line
        self.returncode = returncode
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if self.returncode != 0:
            return _Result("", returncode=self.returncode)
        if "-u" in args:
            return _Result("\n".join(self.timeout_lines) + ("\n" if self.timeout_lines else ""))
        return _Result(self.coverage_line)


def test_latest_trip_attributes_sentinel_trip_to_check_timeouts(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    journal = _FakeSystemJournal(
        ["1797995570.1 x: mishe-containment-check.service: start operation timed out. Terminating."] * 4)
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=journal)
    assert note == (
        "latest containment trip 1.7 min ago: external sentinel missing/stale/failed; "
        "mishe-containment-check.service start timed out 4x in the 300s before the trip "
        "(host stall starved the check and the 20 s sentinel aged out)")
    unit_query = next(call for call in journal.calls if "-u" in call)
    assert "--since" in unit_query and "@600" in unit_query and "@960" in unit_query, "reads the window before the trip"
    assert "--user" not in unit_query, "the containment check is a system unit, not a user unit"


def test_latest_trip_says_no_timeout_when_journal_covers_window(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=_FakeSystemJournal())
    assert note.endswith("; no mishe-containment-check.service start timeout in the journal around the trip")


def test_latest_trip_marks_rotated_journal_unavailable(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=_FakeSystemJournal(coverage_line=""))
    assert note.endswith("; mishe-containment-check.service timeout evidence unavailable (journal rotated past the trip)")


def test_latest_trip_treats_a_quiet_window_as_covered(tmp_path):
    # Review of ab7c549a: an empty 6-minute window read as rotation. The journal still holds an
    # entry at or before the window start, so nothing rotated; the check simply did not run in it.
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    journal = _FakeSystemJournal(coverage_line="500.0 mesh-home btmon[1]: old line\n")
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=journal)
    assert note.endswith("; no mishe-containment-check.service start timeout in the journal around the trip")
    probe = next(call for call in journal.calls if call[:2] == ["--until", "@600"])
    assert "-n" in probe, "bounded probe at the window start"


def test_latest_trip_reports_unreadable_journal(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=_FakeSystemJournal(returncode=1))
    assert note.endswith("; mishe-containment-check.service timeout evidence unreadable")


def test_latest_trip_names_sentinel_loop_gap_when_status_aged_out(tmp_path):
    # 2026-12-31 12:57Z: the check ran every 3 s with no start timeout, but the sentinel's
    # own loop stalled 24.9 s holding the transition lock; the trip note must name that gap.
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    journal = _MarginJournal(sentinel_lines=[_opened(890.0, 1), _opened(914.9, 2)])
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=journal)
    assert note.endswith(
        "; sentinel loop gap 24.9s across the trip (status aged past MAX_AGE 20s)")


def test_latest_trip_omits_gap_when_sentinel_loop_kept_its_cadence(tmp_path):
    import json
    mod = _load()
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    journal = _MarginJournal(sentinel_lines=[_opened(890.0, 1), _opened(892.1, 2), _opened(894.2, 3)])
    note = mod.latest_trip(tmp_path, 1000.0, run_sysj=journal)
    assert "sentinel loop gap" not in note


def test_latest_trip_leaves_non_sentinel_reason_alone_and_skips_old_trips(tmp_path):
    import json
    mod = _load()

    def must_not_be_called(args):
        raise AssertionError("the check journal is only read for a recent sentinel-stale trip")

    (tmp_path / "tripped-900.json").write_text(json.dumps({"at": 900.0, "reason": "cgroup OOM"}))
    assert mod.latest_trip(tmp_path, 1000.0, run_sysj=must_not_be_called) == (
        "latest containment trip 1.7 min ago: cgroup OOM")
    (tmp_path / "tripped-900.json").write_text(
        json.dumps({"at": 900.0, "reason": "external sentinel missing/stale/failed"}))
    assert mod.latest_trip(tmp_path, 900.0 + mod.ATTRIBUTION_MAX_AGE + 1, run_sysj=must_not_be_called) == (
        "latest containment trip 1440.0 min ago: external sentinel missing/stale/failed")


def _oneshot_host(journal_lines, *, result="signal", slice_name="mishe-plants.slice"):
    calls = []
    active = {"up": False}

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-drill-oneshot.service enabled enabled\n")
        if args[:1] == ["show"]:
            state = "active" if active["up"] else "failed"
            res = "success" if active["up"] else result
            return _Result(f"ActiveState={state}\nResult={res}\nRestart=no\nSlice={slice_name}\n")
        if args[:1] == ["start"]:
            active["up"] = True
        return _Result()

    def runj(args):
        return _Result("\n".join(journal_lines) + "\n")

    return calls, run, runj


def test_restart_no_oneshot_killed_by_trip_sweep_is_red_then_started_once():
    # 2026-12-16 09:34Z: the containment trip's kill sweep hit mishe-producer-linked-sites and
    # code-health-lint mid-run; Restart=no left them failed with Result=signal, so the
    # skip/start-limit branches of this check reported "dead after trip: 0".
    mod = _load()
    calls, run, runj = _oneshot_host([
        "Starting mishe-drill-oneshot.service - drill",
        "998.400 mesh-home systemd[1145]: mishe-drill-oneshot.service: Main process exited, code=killed, status=9/KILL",
        "998.400 mesh-home systemd[1145]: mishe-drill-oneshot.service: Failed with result 'signal'.",
    ])
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120, trip_stamps=[1000.0])
    assert code == 2 and lines[0] == "dead after trip: 1" and "mishe-drill-oneshot.service" in lines[1]
    assert not any(c[:1] == ["start"] for c in calls), "no revival inside the grace period"

    code, lines, state = mod.evaluate(state, now=1130.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120, trip_stamps=[1000.0])
    assert code == 2 and "started once (exit 0)" in lines[1]
    assert sum(c[:1] == ["start"] for c in calls) == 1

    code, lines, state = mod.evaluate(state, now=1200.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=120, trip_stamps=[1000.0])
    assert code == 0 and state == {}


def test_restart_no_signal_death_outside_the_trip_window_is_not_revived():
    mod = _load()
    for kill_stamp in (800.0, 1050.0):
        # Far before the trip (e.g. OOM killer) or well after it: not the sweep's kill.
        calls, run, runj = _oneshot_host([
            f"{kill_stamp} mesh-home systemd[1145]: mishe-drill-oneshot.service: "
            "Main process exited, code=killed, status=9/KILL",
        ])
        code, lines, state = mod.evaluate({}, now=1100.0, latch_present=False, run=run, runj=runj,
                                          act=True, grace=0, trip_stamps=[1000.0])
        assert code == 0 and state == {}, kill_stamp
        assert not any(c[:1] == ["start"] for c in calls)


def test_restart_no_signal_kill_superseded_by_a_later_start_is_not_revived():
    mod = _load()
    calls, run, runj = _oneshot_host([
        "999.0 mesh-home systemd[1145]: mishe-drill-oneshot.service: "
        "Main process exited, code=killed, status=9/KILL",
        "Started mishe-drill-oneshot.service - drill",
    ])
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=[1000.0])
    assert code == 0 and state == {}
    assert not any(c[:1] == ["start"] for c in calls)


def test_restart_no_non_signal_failure_is_not_revived():
    mod = _load()
    calls, run, runj = _oneshot_host([
        "999.0 mesh-home systemd[1145]: mishe-drill-oneshot.service: "
        "Main process exited, code=killed, status=9/KILL",
    ], result="exit-code")
    code, lines, state = mod.evaluate({}, now=1000.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_stamps=[1000.0])
    assert code == 0 and state == {}
    assert not any(c[:1] == ["start"] for c in calls)


def _rotated_journal_host(*, exit_stamp, journal=""):
    calls = []

    def run(args):
        calls.append(list(args))
        if args[:1] == ["list-unit-files"]:
            return _Result("mishe-drill-probe.service enabled enabled\n")
        if args[:1] == ["show"] and args[1] == "mishe-drill-probe.service":
            exited = f"ExecMainExitTimestamp=@{exit_stamp}" if exit_stamp is not None else "ExecMainExitTimestamp="
            return _Result("ActiveState=inactive\nResult=success\nRestart=always\n"
                           "Slice=mishe-plants.slice\n" + exited + "\n")
        if args[:1] == ["start"]:
            return _Result()
        return _Result()

    def runj(args):
        return _Result(journal)

    return calls, run, runj


def test_rotated_journal_restart_unit_exit_inside_trip_interval_is_dead_after_trip():
    # 2026-12-22: light-cycle-monitor was killed by the 15:04-15:23Z explicit-stop trip; the journal
    # rotated past its latch skip, so only its exit timestamp still places the death in the trip.
    mod = _load()
    calls, run, runj = _rotated_journal_host(exit_stamp=1005.0)
    code, lines, state = mod.evaluate({}, now=1100.0, latch_present=False, run=run, runj=runj,
                                      act=True, grace=0, trip_intervals=[(1000.0, 1090.0)])
    assert code == 2 and lines[0] == "dead after trip: 1"
    assert any(c[:1] == ["start"] and c[1] == "mishe-drill-probe.service" for c in calls)


def test_rotated_journal_exit_outside_trip_or_live_journal_is_not_revived():
    mod = _load()
    for exit_stamp, journal in ((900.0, ""), (1200.0, ""), (1005.0, "Stopped drill\n")):
        calls, run, runj = _rotated_journal_host(exit_stamp=exit_stamp, journal=journal)
        code, lines, state = mod.evaluate({}, now=1300.0, latch_present=False, run=run, runj=runj,
                                          act=True, grace=0, trip_intervals=[(1000.0, 1090.0)])
        assert code == 0 and state == {}, (exit_stamp, journal)
        assert not any(c[:1] == ["start"] for c in calls)


class _MarginJournal:
    """Fake system journal for the sentinel loop and the containment-check unit."""

    def __init__(self, sentinel_lines=(), timeout_lines=(), returncode=0):
        self.sentinel_lines = list(sentinel_lines)
        self.timeout_lines = list(timeout_lines)
        self.returncode = returncode
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if self.returncode != 0:
            return _Result("", returncode=self.returncode)
        unit = args[args.index("-u") + 1] if "-u" in args else None
        if unit == "mishe-containment.service":
            return _Result("\n".join(self.sentinel_lines))
        if unit == "mishe-containment-check.service":
            return _Result("\n".join(self.timeout_lines))
        return _Result("")


def _opened(at, pid=100):
    return f"{at} host runuser[{pid}]: pam_unix(runuser:session): session opened for user mesh-home(uid=1000)"


def _closed(at, pid=100):
    return f"{at} host runuser[{pid}]: pam_unix(runuser:session): session closed for user mesh-home"


def _write_status(tmp_path, at):
    import json
    path = tmp_path / "status.json"
    path.write_text(json.dumps({"at": at, "state": "READY"}))
    return path


def test_sentinel_margin_reports_max_loop_gap_and_status_age(tmp_path):
    mod = _load()
    status = _write_status(tmp_path, 9997.9)
    journal = _MarginJournal(sentinel_lines=[
        _opened(9990.0, 1), _closed(9990.1, 1),
        _opened(9992.1, 2), _closed(9992.2, 2),
        "garbage line without a timestamp",
        _opened(9999.9, 3), _closed(10000.0, 3),
    ])
    at_risk, line = mod.sentinel_margin(10000.0, journal, status_path=status)
    assert at_risk is False
    assert line == ("sentinel margin: status age 2.1s now; max loop gap 7.8s against MAX_AGE 20s "
                    "(margin 12.2s) in the last 60 min; check-unit start timeouts 0 in the last 60 min")
    sentinel_call = next(c for c in journal.calls if "mishe-containment.service" in c)
    assert "@6400" in sentinel_call, "reads the last hour"


def test_sentinel_margin_alerts_on_a_recent_near_max_age_gap_only(tmp_path):
    mod = _load()
    status = _write_status(tmp_path, 9999.0)
    recent = _MarginJournal(sentinel_lines=[_opened(9980.0, 1), _opened(9998.4, 2)])
    at_risk, line = mod.sentinel_margin(10000.0, recent, status_path=status)
    assert at_risk is True
    assert "max loop gap 18.4s against MAX_AGE 20s (margin 1.6s)" in line

    old = _MarginJournal(sentinel_lines=[_opened(9000.0, 1), _opened(9018.4, 2)])
    at_risk, _ = mod.sentinel_margin(10000.0, old, status_path=status)
    assert at_risk is False, "a stall older than the alert window does not alert"


def test_sentinel_margin_alerts_on_check_timeouts_unless_a_trip_explains_the_window(tmp_path):
    mod = _load()
    status = _write_status(tmp_path, 9999.0)
    journal = _MarginJournal(timeout_lines=[
        "9900.0 host systemd[1]: mishe-containment-check.service: start operation timed out. Terminating."])
    at_risk, line = mod.sentinel_margin(10000.0, journal, status_path=status)
    assert at_risk is True and "check-unit start timeouts 1 in the last 60 min" in line
    at_risk, _ = mod.sentinel_margin(10000.0, journal, status_path=status, trip_stamps=[9950.0])
    assert at_risk is False, "a containment trip in the alert window already explains the stall"
    at_risk, _ = mod.sentinel_margin(10000.0, journal, status_path=status, trip_stamps=[9000.0])
    assert at_risk is True, "an older trip does not explain a recent stall"

    old = _MarginJournal(timeout_lines=[
        "8000.0 host systemd[1]: mishe-containment-check.service: start operation timed out. Terminating."])
    at_risk, line = mod.sentinel_margin(10000.0, old, status_path=status)
    assert at_risk is False, "a timeout older than the alert window does not alert"


def test_sentinel_margin_stays_unknown_when_evidence_is_unreadable_or_status_missing(tmp_path):
    mod = _load()
    journal = _MarginJournal(returncode=1)
    at_risk, line = mod.sentinel_margin(10000.0, journal, status_path=tmp_path / "absent.json")
    assert at_risk is False and line == "sentinel margin UNKNOWN: system journal mishe-containment.service failed: "

    quiet = _MarginJournal()
    at_risk, line = mod.sentinel_margin(10000.0, quiet, status_path=tmp_path / "absent.json")
    assert at_risk is False
    assert line == ("sentinel margin: status age UNKNOWN now; max loop gap none against MAX_AGE 20s "
                    "in the last 60 min; check-unit start timeouts 0 in the last 60 min")

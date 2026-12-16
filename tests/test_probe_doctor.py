import json

import pytest


from mishe_tauftauf import release_promotion as rp

NOW = 1_800_000_000.0


def _site(tmp_path, *, at=NOW - 10, unit=True):
    home = tmp_path / "site"
    (home / "operator").mkdir(parents=True)
    (home / "operator" / "dual-probe.jsonl").write_text(
        json.dumps({"at": at, "event": "minute"}) + "\n" if at is not None else "")
    unit_dir = tmp_path / "units"
    unit_dir.mkdir()
    if unit:
        (unit_dir / rp.DUAL_PROBE).write_text("[Unit]\n")
    return home, unit_dir


@pytest.fixture(autouse=True)
def _no_host_latch(tmp_path, monkeypatch):
    """probe_problems reads the live guard latch; a test must never inherit this host's latch."""
    monkeypatch.setattr(rp, "CONTAINMENT_STATE", tmp_path / "containment")


def _fields(unit_dir, *, state="active", fragment=None):
    return {"FragmentPath": str(unit_dir / rp.DUAL_PROBE) if fragment is None else fragment, "ActiveState": state}


def test_healthy_installed_unit_with_fresh_sample_has_no_problems(tmp_path):
    home, unit_dir = _site(tmp_path)
    assert rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir)) == []


def test_inactive_probe_is_red(tmp_path):
    home, unit_dir = _site(tmp_path)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir, state="failed"))
    assert any("ActiveState=failed" in p for p in problems)

def test_condition_skipped_probe_names_the_cause(tmp_path):
    # 2026-12-11: the containment condition held the peer probes at boot and systemd never retried them,
    # so the bare ActiveState line left the real cause to be rediscovered from journals.
    home, unit_dir = _site(tmp_path)
    fields = {**_fields(unit_dir, state="inactive"), "ConditionResult": "no"}
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=fields)
    assert any("skipped by its condition and never restarted" in p for p in problems)
    met = {**_fields(unit_dir, state="inactive"), "ConditionResult": "yes"}
    assert not any("skipped by its condition" in p for p in rp.probe_problems(home, unit_dir, now=NOW, fields=met))


def test_transient_fragment_is_red_when_installed_unit_exists(tmp_path):
    home, unit_dir = _site(tmp_path)
    fields = _fields(unit_dir, fragment="/run/user/1000/systemd/transient/" + rp.DUAL_PROBE)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=fields)
    assert any("is not the installed unit" in p for p in problems)


def test_stale_sample_is_red_even_when_unit_is_active(tmp_path):
    home, unit_dir = _site(tmp_path, at=NOW - 600)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir))
    assert problems == [f"root-fs probe: newest sample 600s old (limit {rp.PROBE_STALE_S}s)"]


def test_missing_sample_file_is_red(tmp_path):
    home, unit_dir = _site(tmp_path)
    (home / "operator" / "dual-probe.jsonl").unlink()
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir))
    assert any("no readable sample" in p for p in problems)


def test_missing_installed_unit_is_red(tmp_path):
    home, unit_dir = _site(tmp_path, unit=False)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir))
    assert any("installed unit" in p and "missing" in p for p in problems)


def test_systemctl_failure_is_red_not_green(tmp_path):
    home, unit_dir = _site(tmp_path)

    def broken(**kw):
        raise FileNotFoundError("systemctl")
    original = rp._probe_fields
    rp._probe_fields = broken
    try:
        out = rp.probe_problems(home, unit_dir, now=NOW)
    finally:
        rp._probe_fields = original
    assert any("systemctl unreadable" in p for p in out)


def test_probe_show_timeout_is_capped_by_the_remaining_budget(tmp_path, monkeypatch):
    """Review #303049: the fixed 30 s root-fs probe show cannot outlive the observer budget."""
    from types import SimpleNamespace
    from mishe_tauftauf import work_boundary as wb

    home, unit_dir = _site(tmp_path)
    monkeypatch.setattr(wb, "time", SimpleNamespace(monotonic=lambda: 0.0))
    timeouts = []

    def probe(**kw):
        timeouts.append(kw["timeout"])
        return _fields(unit_dir)

    monkeypatch.setattr(rp, "_probe_fields", probe)
    assert rp.probe_problems(home, unit_dir, now=NOW, deadline=5.0) == []
    assert timeouts == [5.0]  # min(30, remaining 5), not the fixed 30 s default


def test_probe_timeout_is_red_not_green(tmp_path, monkeypatch):
    """A timed-out root-fs show is reported unreadable, never a healthy probe."""
    import subprocess

    home, unit_dir = _site(tmp_path)

    def slow(**kw):
        raise subprocess.TimeoutExpired(kw["timeout"], ["systemctl", "show"])

    monkeypatch.setattr(rp, "_probe_fields", slow)
    out = rp.probe_problems(home, unit_dir, now=NOW)
    assert any("systemctl unreadable" in p for p in out)


def test_plant_doctor_reads_its_own_probe_not_the_main_one(tmp_path, monkeypatch):
    """Two plants share one user manager: a plant's dead probe must not be hidden by the main probe being active."""
    import subprocess

    home, unit_dir = _site(tmp_path, unit=False)
    (unit_dir / "m2shell-dual-probe.service").write_text("[Unit]\n")
    (unit_dir / "mishe-dual-probe.service").write_text("[Unit]\n")
    state = {"mishe-dual-probe.service": "active", "m2shell-dual-probe.service": "inactive"}

    def show(argv, text=True, timeout=None):
        unit = argv[argv.index("show") + 1]
        return f"FragmentPath={unit_dir / unit}\nActiveState={state[unit]}\n"

    monkeypatch.setattr(subprocess, "check_output", show)
    out = rp.probe_problems(home, unit_dir, now=NOW, prefix="m2shell")
    assert any("m2shell-dual-probe.service ActiveState=inactive" in p for p in out)
    assert rp.probe_problems(home, unit_dir, now=NOW) == []
    state["m2shell-dual-probe.service"] = "active"
    assert rp.probe_problems(home, unit_dir, now=NOW, prefix="m2shell") == []


def _latched(tmp_path, reason="explicit stop", at=NOW - 120):
    state = tmp_path / "containment"
    state.mkdir(exist_ok=True)
    (state / "tripped").write_text(json.dumps({"at": at, "reason": reason, "observation": None}))
    return state


def test_condition_skip_under_a_latch_names_the_guard_not_a_dead_probe(tmp_path):
    # 2026-12-16 13:12Z: a watchdog trip latched the plant, the guard stopped the probe and the doctor
    # said "skipped by its condition and never restarted", so the wake hunted a dead probe.
    _latched(tmp_path)
    home, unit_dir = _site(tmp_path)
    fields = {**_fields(unit_dir, state="inactive"), "ConditionResult": "no"}
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=fields)
    assert any("host containment latch 'tripped' (reason 'explicit stop'" in p for p in problems)
    assert not any("never restarted" in p for p in problems)


def test_stale_sample_under_a_latch_says_the_probe_writes_none_by_design(tmp_path):
    _latched(tmp_path, reason="host filesystem probe unavailable")
    home, unit_dir = _site(tmp_path, at=NOW - 600)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir, state="inactive"))
    assert any("newest sample 600s old" in p for p in problems)
    assert any("host containment latch 'tripped'" in p and "by design" in p for p in problems)


def test_emergency_latch_is_named_when_no_trip_latch_exists(tmp_path):
    (tmp_path / "containment").mkdir()
    (tmp_path / "containment" / "emergency").write_text(json.dumps({"at": NOW - 60, "reason": "cgroup OOM"}))
    home, unit_dir = _site(tmp_path)
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=_fields(unit_dir, state="inactive"))
    assert any("host containment latch 'emergency' (reason 'cgroup OOM'" in p for p in problems)


def test_unreadable_latch_is_named_not_ignored(tmp_path):
    (_latched(tmp_path) / "tripped").write_text("{not json")
    home, unit_dir = _site(tmp_path)
    fields = {**_fields(unit_dir, state="inactive"), "ConditionResult": "no"}
    problems = rp.probe_problems(home, unit_dir, now=NOW, fields=fields)
    assert any("latch 'tripped' (reason 'unreadable (JSONDecodeError)'" in p for p in problems)

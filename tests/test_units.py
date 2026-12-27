import os
import sys
from pathlib import Path

import pytest

from mishe_tauftauf import signal_store as store, units

ROLES = ["genome", "health", "docs"]


@pytest.fixture
def cfg(tmp_path):
    home = tmp_path / "site"
    store.register(home, "ci", max_age=600, subscribers=["genome"])
    pin = tmp_path / "rel" / "src"                      # a real (empty) pinned package, so doctor sees a valid pin
    (pin / "mishe_tauftauf").mkdir(parents=True)
    (pin / "mishe_tauftauf" / "__init__.py").write_text("", encoding="utf-8")
    for root in (pin.parent, tmp_path / "repo"):       # the relay check both sources may name; doctor needs it present
        (root / "checks").mkdir(parents=True, exist_ok=True)
        (root / "checks" / "human-typed-relayed.py").write_text("", encoding="utf-8")
    (home / "bin").mkdir(parents=True)                  # a complete operator wrapper, so doctor sees a valid pin
    (home / "bin" / "mishe-tauftauf").write_text(
        f"#!/bin/sh\nexport PYTHONPATH={pin}\nexec python -m mishe_tauftauf \"$@\"\n", encoding="utf-8")
    return units.Config(home=home, repo=tmp_path / "repo", python="/usr/bin/python3",
                        pythonpath=str(pin), unit_dir=tmp_path / "units")


def test_render_is_deterministic_and_marked(cfg):
    a = units.render(cfg, ROLES)
    assert a == units.render(cfg, ROLES)
    assert all(text.startswith(units.MARKER) for text in a.values())


def test_every_role_gets_a_path_unit_watching_inbox_and_subscribed_signals(cfg):
    files = units.render(cfg, ROLES)
    genome = files["mishe-wake-genome.path"]
    assert f"PathChanged={cfg.home}/inbox/genome" in genome
    assert f"PathChanged={cfg.home}/signals/ci.json" in genome
    assert "Unit=mishe-wake-debounce-genome.service" in genome
    assert "signals/ci" not in files["mishe-wake-docs.path"]
    assert ".seen" not in "".join(files.values())            # freshness sidecar never triggers


def test_wake_service_is_bounded_oneshot_with_onfailure(cfg):
    svc = units.render(cfg, ROLES)["mishe-wake@.service"]
    for needle in ("Type=oneshot", "TimeoutStartSec=", "MemoryHigh=1536M", "MemoryMax=", "OnFailure=mishe-failed@%n.service",
                   "wake %i", f"MISHE_SEED_HOME={cfg.home}", "KillMode=control-group"):
        assert needle in svc
    # RuntimeMaxSec is ignored for Type=oneshot; the start timeout is the real hard cap.
    assert "RuntimeMaxSec=" not in svc


def test_wake_start_is_refused_while_a_hold_or_delivery_admission_stands(cfg):
    # 2026-11-11: a held plant's path-triggered wake starts spent the host StartLimitBurst budget and
    # turned mishe-wake@genome.service RED (73rd start-limit-hit). A start skipped by an unmet condition
    # is not counted toward the limit, so the generated wake now refuses the no-op start entirely.
    files = units.render(cfg, ROLES)
    svc = files["mishe-wake@.service"]
    assert f"ConditionPathExists=!{cfg.home}/work/delivery-admission.json" in svc
    assert f"ConditionPathExists=!{cfg.home}/hold" not in svc
    for role in ROLES:
        hold = files[f"mishe-wake@{role}.service.d/10-hold.conf"]
        assert f"ConditionPathExists=!{cfg.home}/hold" in hold


def test_every_wake_including_the_speaker_is_fenced_by_a_hold(cfg):
    """A promotion hold must not gain a new shared-lock holder while it drains."""
    files = units.render(cfg, [*ROLES, "speaker"])
    assert f"ConditionPathExists=!{cfg.home}/work/delivery-admission.json" in files["mishe-wake@.service"]
    for role in [*ROLES, "speaker"]:
        assert f"ConditionPathExists=!{cfg.home}/hold" in files[f"mishe-wake@{role}.service.d/10-hold.conf"]


def test_lifeline_roles_get_the_lifeline_slice_dropin(cfg):
    files = units.render(cfg, ROLES)
    assert "Slice=mishe-lifeline.slice" in files["mishe-wake@genome.service.d/10-slice.conf"]
    assert "Slice=mishe-plants.slice" in files["mishe-wake@docs.service.d/10-slice.conf"]


def test_no_wake_memory_role_exception_renders_dropin(cfg):
    """Role-specific memory drop-ins render only when declared; none are declared now."""
    files = units.render(cfg, ["discover", "docs"])
    assert "mishe-wake@discover.service.d/10-memory.conf" not in files
    assert "mishe-wake@docs.service.d/10-memory.conf" not in files
    assert units.wake_memory_high_bytes("discover") == units.WAKE_MEMORY_HIGH_BYTES
    assert units.wake_memory_high_bytes("docs") == units.WAKE_MEMORY_HIGH_BYTES


def test_no_alert_units_and_one_failure_target(cfg):
    names = units.render(cfg, ROLES)
    assert "mishe-failed@.service" in names
    assert not [n for n in names if "alert" in n]


def test_producer_gets_timer_and_oneshot_service(cfg):
    producers = [units.Producer(name="devto", command=["/bin/true"], every_seconds=300, timeout=60)]
    files = units.render(cfg, ROLES, producers=producers)
    assert "OnUnitActiveSec=300" in files["mishe-producer-devto.timer"] or "OnCalendar" in files["mishe-producer-devto.timer"]
    assert "OnFailure=mishe-failed@%n.service" in files["mishe-producer-devto.service"]
    assert "MemoryHigh=1536M" in files["mishe-producer-devto.service"]
    # 2026-12-15 06:40:39Z: devto got TERM 122 s into a 480 s check (no `Stopping` line), and the next
    # run succeeded; an externally killed producer must not read as a failed check.
    assert "SuccessExitStatus=SIGTERM" in files["mishe-producer-devto.service"]


def test_producer_timers_are_jittered_so_equal_periods_do_not_fire_in_lockstep(cfg):
    producers = [
        units.Producer(name="fast", command=["/bin/true"], every_seconds=300, timeout=60),
        units.Producer(name="tiny", command=["/bin/true"], every_seconds=8, timeout=60),
        units.Producer(name="slow", command=["/bin/true"], every_seconds=3600, timeout=60),
    ]
    files = units.render(cfg, ROLES, producers=producers)
    assert "RandomizedDelaySec=75" in files["mishe-producer-fast.timer"]
    assert "RandomizedDelaySec=2" in files["mishe-producer-tiny.timer"]
    assert "RandomizedDelaySec=120" in files["mishe-producer-slow.timer"]
    assert "AccuracySec=5s" in files["mishe-producer-fast.timer"]


def test_producer_execstart_keeps_a_spaced_argument_as_one_word(cfg):
    # systemd splits ExecStart on whitespace: an unquoted "living room" reached the collector as two arguments,
    # argparse rejected "room" (exit 2) and the household camera signal went RED on 2026-11-07.
    cmd = ["/usr/bin/python3", "tool.py", "camera", "--room", "living room", "--path", "a$b%c\\d\"e"]
    producers = [units.Producer(name="cam", command=cmd, every_seconds=60, timeout=120)]
    line = next(l for l in units.render(cfg, ROLES, producers=producers)["mishe-producer-cam.service"].splitlines()
                if l.startswith("ExecStart="))
    assert '"living room"' in line
    assert "a$$b%%c" in line
    assert "ExecStart=/usr/bin/python3 tool.py camera --room " in line


def test_typed_relay_units_run_the_pinned_check(cfg):
    # 2026-11-20: the first relay was hand-written into the unit dir and ran the
    # working tree's script, so it was neither delivery-pinned nor installed on a
    # fresh plant. The generated form must name the release's copy for execution
    # and the shared checkout only as the --repo argument the check observes.
    (Path(cfg.pythonpath).resolve().parent / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (cfg.home / "human-typed").mkdir(parents=True)   # sessions ran here; the cursor is the durable evidence
    (cfg.home / "human-typed" / "cursor.json").write_text('{"abc.jsonl": 10}\n', encoding="utf-8")
    files = units.render(cfg, ROLES)
    svc = files["mishe-human-typed-relay.service"]
    timer = files["mishe-human-typed-relay.timer"]
    source = Path(cfg.pythonpath).resolve().parent          # release root; src/ is only its PYTHONPATH
    assert f"ExecStart={cfg.python} {source}/checks/human-typed-relayed.py" in svc
    assert f" --repo {cfg.repo} --relay" in svc
    assert f"{cfg.repo}/checks/human-typed-relayed.py" not in svc
    assert "Type=oneshot" in svc and "TimeoutStartSec=60" in svc
    assert "OnUnitActiveSec=300" in timer
    assert "Unit=mishe-human-typed-relay.service" in timer


def test_typed_relay_unit_is_not_emitted_when_the_pinned_release_lacks_the_check(cfg):
    # 2026-12-08: a pin older than checks/human-typed-relayed.py got a unit that failed every
    # 5 minutes and sync reported nothing. The pair is omitted and doctor names the gap.
    source = Path(cfg.pythonpath).resolve().parent
    (source / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (source / "checks" / "human-typed-relayed.py").unlink(missing_ok=True)
    files = units.render(cfg, ROLES)
    assert f"{cfg.prefix}-human-typed-relay.service" not in files
    assert f"{cfg.prefix}-human-typed-relay.timer" not in files
    problems = units.relay_script_problems(cfg)
    assert problems and "typed relay not emitted" in problems[0]
    (source / "checks").mkdir(exist_ok=True)
    (source / "checks" / "human-typed-relayed.py").write_text("", encoding="utf-8")
    (cfg.home / "human-typed").mkdir(parents=True)
    (cfg.home / "human-typed" / "cursor.json").write_text('{"abc.jsonl": 10}\n', encoding="utf-8")
    assert f"{cfg.prefix}-human-typed-relay.service" in units.render(cfg, ROLES)
    assert units.relay_script_problems(cfg) == []


def test_typed_relay_unit_is_not_emitted_where_claude_code_never_ran(cfg):
    # 2026-12-09: bssh-human-typed-relay failed UNKNOWN every 5 minutes (x3 in 10 min) because
    # ~/.claude/projects/-home-mesh-home-bssh never existed: a builder-only host has no
    # interactive Claude sessions to relay. No sessions dir and no cursor -> omit the pair.
    (Path(cfg.pythonpath).resolve().parent / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    assert not units.claude_sessions_dir(cfg.repo).is_dir()
    files = units.render(cfg, ROLES)
    assert f"{cfg.prefix}-human-typed-relay.service" not in files
    assert f"{cfg.prefix}-human-typed-relay.timer" not in files
    assert units.relay_script_problems(cfg) == []      # the check exists; only this host has nothing to relay
    # The check creates cursor.json holding {} on its first run even with no transcript (bssh), so an
    # empty cursor is not evidence and the pair stays omitted.
    (cfg.home / "human-typed").mkdir(parents=True)
    (cfg.home / "human-typed" / "cursor.json").write_text("{}\n", encoding="utf-8")
    assert f"{cfg.prefix}-human-typed-relay.service" not in units.render(cfg, ROLES)
    # A cursor that already relayed a session keeps the relay after the sessions dir moves away.
    (cfg.home / "human-typed" / "cursor.json").write_text('{"abc.jsonl": 120}\n', encoding="utf-8")
    assert f"{cfg.prefix}-human-typed-relay.service" in units.render(cfg, ROLES)
    assert units.relay_script_problems(cfg) == []


def test_inbound_relay_units_run_the_pinned_check_where_the_duty_is_declared(cfg):
    source = Path(cfg.pythonpath).resolve().parent
    (source / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    service = "mishe-human-inbound-relay.service"
    assert service not in units.render(cfg, ROLES)

    duty = units.Producer(name="human-inbound-relayed", command=["/bin/true"], every_seconds=120)
    files = units.render(cfg, ROLES, producers=[duty])
    assert f"ExecStart={cfg.python} -I {source}/checks/human-inbound-relayed.py --home {cfg.home} --relay" in files[service]
    assert f"Environment=PYTHONPATH={cfg.pythonpath}" in files[service]
    assert "TimeoutStartSec=60" in files[service]
    timer = files["mishe-human-inbound-relay.timer"]
    assert "OnBootSec=60" in timer and "OnUnitActiveSec=300" in timer
    assert f"Unit={service}" in timer


def test_dual_probe_is_a_durable_restarting_monitor_routed_to_failure(cfg):
    svc = units.render(cfg, ROLES)["mishe-dual-probe.service"]
    for needle in ("Type=simple", "Restart=always", "RestartSec=60", "WantedBy=default.target",
                   f"ExecStart=/usr/bin/python3 -I {cfg.home}/operator/dual_probe.py",
                   "OnFailure=mishe-failed@%n.service", f"WorkingDirectory={cfg.home}/operator",
                   "Slice=mishe-plants.slice", f"MISHE_SEED_HOME={cfg.home}"):
        assert needle in svc
    assert "Type=oneshot" not in svc and "RuntimeMaxSec" not in svc
    assert "PYTHONPATH" not in svc      # stdlib-only probe: a release pin would make it a pinned non-oneshot

def test_dual_probe_has_a_timer_so_a_containment_skip_is_retried(cfg):
    # A start skipped by ConditionPathExists is never retried by systemd, and Restart=always
    # covers a crash only: rtail/nginx2root probes stayed dead from 2026-12-13 to 16:07Z.
    timer = units.render(cfg, ROLES)["mishe-dual-probe.timer"]
    for needle in ("OnBootSec=5min", "OnUnitInactiveSec=5min", "Unit=mishe-dual-probe.service",
                   "WantedBy=timers.target"):
        assert needle in timer


def test_dual_probe_has_no_slice_when_scratch_namespaces_are_used(cfg):
    scratch = units.Config(home=cfg.home, repo=cfg.repo, python=cfg.python, pythonpath=cfg.pythonpath,
                           unit_dir=cfg.unit_dir, plants_slice=None, lifeline_slice=None)
    assert "Slice=" not in units.render(scratch, ROLES)["mishe-dual-probe.service"]


def test_sync_writes_and_is_idempotent_and_removes_stale_generated_only(cfg):
    calls = []
    cfg.unit_dir.mkdir(parents=True)
    (cfg.unit_dir / "android-body-genome.service").write_text("[Unit]\n")        # not ours
    (cfg.unit_dir / "mishe-wake-gone.path").write_text(units.MARKER + "\n[Path]\n")  # ours, stale
    first = units.sync(cfg, ROLES, runner=calls.append)
    assert "mishe-wake-gone.path" in first.removed and not (cfg.unit_dir / "mishe-wake-gone.path").exists()
    assert (cfg.unit_dir / "android-body-genome.service").exists()
    second = units.sync(cfg, ROLES, runner=calls.append)
    assert second.written == [] and second.removed == []

def test_sync_retires_signals_listed_as_retired_in_duties_manifest(cfg):
    # 2026-12-15: retiring the local-engine-probe duty removed its timer via
    # sync, but its registry entry survived, so signal-coverage read it stale
    # forever until a hand `signal retire`. Sync must prune what the manifest
    # lists as retired, and never a name a declared producer still carries.
    import json as _json
    (cfg.repo / "duties.json").write_text(_json.dumps({
        "duties": [], "retired": [{"units": ["gone-probe"], "why": "trial over"}],
    }), encoding="utf-8")
    store.register(cfg.home, "gone-probe", max_age=300, subscribers=["health"])
    store.register(cfg.home, "failed-mishe-producer-gone-probe-service",
                   max_age=604800, subscribers=["health"])
    store.register(cfg.home, "kept-probe", max_age=300, subscribers=["health"])
    kept = units.Producer(name="kept-probe", command=["/bin/true"], every_seconds=300)
    report = units.sync(cfg, ROLES, producers=[kept], runner=lambda c: None)
    assert set(report.retired) == {"gone-probe", "failed-mishe-producer-gone-probe-service"}
    assert "gone-probe" not in store.registry(cfg.home)
    assert "failed-mishe-producer-gone-probe-service" not in store.registry(cfg.home)
    assert "kept-probe" in store.registry(cfg.home)
    again = units.sync(cfg, ROLES, producers=[kept], runner=lambda c: None)
    assert again.retired == []


def test_sync_retires_signal_of_prefixed_retired_producer_unit(cfg):
    # 2026-12-22: duties.json retired the real unit name
    # mishe-producer-note3-body-app.service but the signal is note3-body-app.
    # Pruning derived candidates only from the prefixed stem, so the orphan
    # registration stayed and signal-coverage read it stale forever.
    import json as _json
    (cfg.repo / "duties.json").write_text(_json.dumps({
        "duties": [], "retired": [{"units": ["mishe-producer-gone-sampler.service"],
                                    "why": "dead device"}],
    }), encoding="utf-8")
    store.register(cfg.home, "gone-sampler", max_age=900, subscribers=["senses"])
    store.register(cfg.home, "failed-mishe-producer-gone-sampler-service",
                   max_age=604800, subscribers=["health"])
    report = units.sync(cfg, ROLES, runner=lambda c: None)
    assert set(report.retired) == {"gone-sampler", "failed-mishe-producer-gone-sampler-service"}
    assert "gone-sampler" not in store.registry(cfg.home)
    assert "failed-mishe-producer-gone-sampler-service" not in store.registry(cfg.home)


def test_sync_reclaims_a_foreign_marked_unit_of_ours_and_doctor_goes_green(cfg):
    # 2026-11-20 03:54Z: the second plant's promotion rendered with prefix="mishe"
    # but its own MARKER, rewriting 179 of this plant's units so doctor saw them
    # missing. Before 92f11a14 a bare sync reclaimed them (how 03:54Z recovered at
    # 04:05:47Z); the guard made sync refuse them and left doctor RED until a manual unlink.
    text = units.render(cfg, ROLES)["mishe-wake@.service"]
    path = cfg.unit_dir / "mishe-wake@.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    foreign = "# nginx2root-generated: nginx2root observation runtime (edit nothing here; run `mishe sync`)\n" + text.split("\n", 1)[1]
    path.write_text(foreign, encoding="utf-8")
    assert "mishe-wake@.service: missing" in units.doctor(cfg, ROLES).problems

    report = units.sync(cfg, ROLES, runner=lambda c: None)
    assert "mishe-wake@.service" in report.reclaimed
    assert "mishe-wake@.service" in report.written
    assert path.read_text(encoding="utf-8") == text
    assert units.doctor(cfg, ROLES).state == "GREEN"

    again = units.sync(cfg, ROLES, runner=lambda c: None)
    assert again.reclaimed == [] and again.written == []


def test_sync_leaves_a_foreign_plants_own_named_unit_alone(cfg):
    # The nginx2root-marked witness/nginxsec survivors in the shared unit dir are
    # not paths we render: neither reclaim nor stale removal may touch them.
    foreign_path = cfg.unit_dir / "mishe-wake@witness.service"
    foreign_path.parent.mkdir(parents=True, exist_ok=True)
    foreign_text = "# nginx2root-generated: nginx2root observation runtime\n[Service]\n"
    foreign_path.write_text(foreign_text, encoding="utf-8")
    report = units.sync(cfg, ROLES, runner=lambda c: None)
    assert "mishe-wake@witness.service" not in report.reclaimed
    assert "mishe-wake@witness.service" not in report.removed
    assert foreign_path.read_text(encoding="utf-8") == foreign_text

def test_sync_and_doctor_derive_the_marker_from_the_prefix(cfg):
    # 2026-12-16: main-checkout code synced --prefix gk under the mishe marker, so
    # gk-doctor read all 57 units as foreign. 2026-12-25: main-pinned sibling
    # promotion syncs a sibling prefix, so the marker follows the prefix everywhere:
    # render writes gk's marker, sync reclaims and doctor judge against that marker,
    # and neither plant's units are touched by the other's sync.
    import dataclasses

    sibling = dataclasses.replace(cfg, prefix="gk")
    units.sync(cfg, ROLES, runner=lambda c: None)
    before = {rel: (cfg.unit_dir / rel).read_text(encoding="utf-8") for rel in units.render(cfg, ROLES)}
    report = units.sync(sibling, ROLES, runner=lambda c: None)
    gk = [rel for rel in report.written if rel.startswith("gk-")]
    assert gk and (cfg.unit_dir / gk[0]).read_text(encoding="utf-8").startswith(units.marker_for("gk"))
    assert units.doctor(sibling, ROLES).state == "GREEN"
    assert units.doctor(cfg, ROLES).state == "GREEN"
    for rel, text in before.items():
        assert (cfg.unit_dir / rel).read_text(encoding="utf-8") == text


def test_doctor_names_a_foreign_marker_at_our_path(cfg):
    # Doctor's units slice is the detector for the 03:54Z collision. It used to say
    # only "...: missing" because _installed() skips foreign markers, hiding the cause.
    text = units.render(cfg, ROLES)["mishe-wake@.service"]
    path = cfg.unit_dir / "mishe-wake@.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# nginx2root-generated: nginx2root observation runtime\n" + text.split("\n", 1)[1],
        encoding="utf-8",
    )
    problems = units.doctor(cfg, ROLES).problems
    assert "mishe-wake@.service: missing" in problems        # unchanged consumer contract
    assert any("foreign-generated by nginx2root" in p and "mishe sync" in p for p in problems)


def test_doctor_leads_a_mass_collision_with_count_and_owner(cfg):
    # The 03:54Z collision rewrote 179 units; doctor_reason cuts at 400 chars. The RED
    # edge must still name the scope and the one reclaim action, not four ambiguous units.
    rendered = units.render(cfg, ROLES)
    for rel, text in rendered.items():
        path = cfg.unit_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# nginx2root-generated: ...\n" + text.split("\n", 1)[1], encoding="utf-8")
    report = units.doctor(cfg, ROLES)
    n = len(rendered)
    assert report.problems[0] == (
        f"{n} of our units are foreign-generated by nginx2root; run `mishe sync` to reclaim them all"
    )
    assert f"{list(rendered)[0]}: missing" in report.problems        # per-unit contract kept
    from mishe_tauftauf import runtime_cli
    assert runtime_cli.doctor_reason(report).startswith(f"{n} of our units")


def test_doctor_no_count_line_for_a_single_collision(cfg):
    text = units.render(cfg, ROLES)["mishe-wake@.service"]
    path = cfg.unit_dir / "mishe-wake@.service"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# nginx2root-generated: ...\n" + text.split("\n", 1)[1], encoding="utf-8")
    problems = units.doctor(cfg, ROLES).problems
    assert not any("of our units are foreign-generated by" in p for p in problems)


def test_doctor_plain_missing_when_the_file_is_absent(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    (cfg.unit_dir / "mishe-wake@.service").unlink()
    problems = units.doctor(cfg, ROLES).problems
    assert "mishe-wake@.service: missing" in problems
    assert not any("foreign-generated" in p for p in problems)

def test_doctor_start_limit_covers_the_pin_parse_not_just_a_quiet_run(cfg):
    import re
    # Measured 2026-12-11: a GREEN run used ~9 s CPU but took 106 s wall on a loaded host and was
    # killed at 120 s; the pin parse alone is ~13 s. The limit must be minutes, not the old 120 s.
    svc = units.render(cfg, ROLES)["mishe-doctor.service"]
    limit = int(re.search(r"TimeoutStartSec=(\d+)", svc).group(1))
    assert limit == units.DOCTOR_TIMEOUT and limit >= 300


def test_a_failed_unit_write_leaves_the_installed_unit_intact(cfg, monkeypatch):
    calls = []
    units.sync(cfg, ROLES, runner=calls.append)
    path = cfg.unit_dir / "mishe-wake-genome.path"
    before = path.read_text(encoding="utf-8")
    changed = dict(units.render(cfg, ROLES))                # a real render, so sync wants to rewrite
    changed["mishe-wake-genome.path"] += "# changed\n"
    monkeypatch.setattr(units, "render", lambda *a, **k: changed)

    def refuse_replace(*_a, **_k):
        raise OSError("read-only unit dir")

    monkeypatch.setattr(units.os, "replace", refuse_replace)
    with pytest.raises(OSError):
        units.sync(cfg, ROLES, runner=calls.append)
    assert path.read_text(encoding="utf-8") == before       # the old unit survives, whole
    assert not [p for p in cfg.unit_dir.iterdir() if p.name.startswith(".")]


def test_a_leaked_hidden_temp_file_is_not_read_as_an_installed_unit(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert units.doctor(cfg, ROLES).state == "GREEN"
    (cfg.unit_dir / ".mishe-wake-genome.path.999.tmp").write_text(units.MARKER + "\n[Path]\n")
    assert units.doctor(cfg, ROLES).problems == []          # a crash's leftover must not RED the site


def test_a_sibling_plants_marked_units_are_neither_stale_nor_removed(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    sibling = cfg.unit_dir / "m2shell-human-typed-relay.service"
    sibling.write_text(units.MARKER + "\n[Service]\nType=oneshot\n", encoding="utf-8")
    assert units.doctor(cfg, ROLES).problems == []           # not reported as our stale unit
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert sibling.exists()                                   # sync must not unlink another plant's unit


def test_doctor_green_when_units_match(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    report = units.doctor(cfg, ROLES)
    assert report.state == "GREEN" and report.problems == []


def test_doctor_red_on_drift_and_missing_never_silent(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    (cfg.unit_dir / "mishe-wake-genome.path").write_text(units.MARKER + "\ntampered\n")
    (cfg.unit_dir / "mishe-wake@.service").unlink()
    report = units.doctor(cfg, ROLES)
    assert report.state == "RED"
    assert any("mishe-wake-genome.path" in p and "drift" in p for p in report.problems)
    assert any("mishe-wake@.service" in p and "missing" in p for p in report.problems)


def test_doctor_waits_out_a_promotion_sync_before_calling_unit_drift(cfg):
    # 2026-12-25 13:12Z: activate() moves the pin before run_units(sync) rewrites the
    # units. A doctor run overlapping that ~7 s sync rendered expected from the new
    # release (relay units embed its path) and read old installed units, reporting
    # drift that sync cleared seconds later. Activation holds the dispatch lock
    # exclusively throughout; doctor must wait for the sync to settle and compare
    # again before reporting.
    import dataclasses
    import fcntl
    import threading
    from mishe_tauftauf.core.state import DispatchStore

    home = cfg.home
    (Path(cfg.pythonpath).resolve().parent / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (home / "human-typed").mkdir(parents=True, exist_ok=True)
    (home / "human-typed" / "cursor.json").write_text('{"abc.jsonl": 10}\n', encoding="utf-8")

    new_root = home.parent / "rel2"
    (new_root / "src" / "mishe_tauftauf").mkdir(parents=True)
    (new_root / "src" / "mishe_tauftauf" / "__init__.py").write_text("", encoding="utf-8")
    (new_root / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (new_root / "checks").mkdir(parents=True)
    (new_root / "checks" / "human-typed-relayed.py").write_text("", encoding="utf-8")
    new_cfg = dataclasses.replace(cfg, pythonpath=str(new_root / "src"))

    old_units = units.render(cfg, ROLES)
    new_units = units.render(new_cfg, ROLES)
    assert old_units["mishe-human-typed-relay.service"] != new_units["mishe-human-typed-relay.service"]
    cfg.unit_dir.mkdir(parents=True, exist_ok=True)
    for rel, text in old_units.items():
        path = cfg.unit_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    lock_path = DispatchStore(home / "dispatch").lock_path
    handle = lock_path.open("a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    read_done = threading.Event()
    result = {}

    def phase(what):
        if what == "doctor read installed units":
            read_done.set()

    def run():
        try:
            result["report"] = units.doctor(new_cfg, ROLES, phase=phase)
        except Exception as exc:  # surfaced by the assertion below
            result["error"] = exc

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert read_done.wait(10), "doctor never read the installed units"
        # The activation's sync rewrites units while its exclusive lock is still held.
        for rel, text in new_units.items():
            path = cfg.unit_dir / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
    worker.join(15)
    assert not worker.is_alive()
    assert "error" not in result, result.get("error")
    assert result["report"].state == "GREEN", result["report"].problems


def test_doctor_releases_plant_lock_while_waiting_for_a_promotion_sync(cfg, monkeypatch):
    # 2026-12-27 08:06Z: doctor held the shared plant lock while waiting for the
    # exclusive dispatch lock of an activation whose sync needed the plant lock
    # exclusively. The wait expired at 60 s, then doctor reported relay-unit drift
    # 7 s before sync rewrote the units. Dropping the plant lock around the wait
    # lets the sync proceed and the recompare see the new units.
    import dataclasses
    import fcntl
    import json
    import threading
    from mishe_tauftauf import plant_lock
    from mishe_tauftauf.core.state import DispatchStore

    monkeypatch.setattr(units, "DOCTOR_PROMOTION_SETTLE_S", 2.0)
    monkeypatch.setattr(units, "DOCTOR_PROMOTION_POLL_S", 0.1)

    home = cfg.home
    (Path(cfg.pythonpath).resolve().parent / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (home / "human-typed").mkdir(parents=True, exist_ok=True)
    (home / "human-typed" / "cursor.json").write_text('{"abc.jsonl": 10}\n', encoding="utf-8")

    new_root = home.parent / "rel2"
    (new_root / "src" / "mishe_tauftauf").mkdir(parents=True)
    (new_root / "src" / "mishe_tauftauf" / "__init__.py").write_text("", encoding="utf-8")
    (new_root / "duties.json").write_text('{"duties": []}', encoding="utf-8")
    (new_root / "checks").mkdir(parents=True)
    (new_root / "checks" / "human-typed-relayed.py").write_text("", encoding="utf-8")
    new_cfg = dataclasses.replace(cfg, pythonpath=str(new_root / "src"))

    old_units = units.render(cfg, ROLES)
    new_units = units.render(new_cfg, ROLES)
    assert old_units["mishe-human-typed-relay.service"] != new_units["mishe-human-typed-relay.service"]
    cfg.unit_dir.mkdir(parents=True, exist_ok=True)
    for rel, text in old_units.items():
        path = cfg.unit_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    # Bind the plant so the guard locks the shared unit dir (live=True).
    (home / "plant.json").write_text(json.dumps({"prefix": cfg.prefix}), encoding="utf-8")
    (cfg.unit_dir / "mishe-plants.json").write_text(
        json.dumps({"plants": {cfg.prefix: {"home": str(home.resolve())}}}), encoding="utf-8")

    lock_path = DispatchStore(home / "dispatch").lock_path
    handle = lock_path.open("a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    hold = plant_lock.Hold(home, cfg.prefix, cfg.unit_dir, live=True, bind=False)
    at_compare = threading.Event()
    result = {}

    def phase(what):
        if what == "doctor checked relay, wrapper pin and cross-plant releases":
            at_compare.set()

    def doctor_run():
        try:
            with hold:
                result["report"] = units.doctor(new_cfg, ROLES, phase=phase, settle_pause=hold.paused)
        except Exception as exc:
            result["error"] = exc

    def sync_run():
        try:
            with plant_lock.guard(home, cfg.prefix, cfg.unit_dir, live=True, bind=True):
                for rel, text in new_units.items():
                    path = cfg.unit_dir / rel
                    path.write_text(text, encoding="utf-8")
            result["synced"] = True
        except Exception as exc:
            result["sync_error"] = exc

    doctor_thread = threading.Thread(target=doctor_run)
    doctor_thread.start()
    sync_thread = threading.Thread(target=sync_run)
    try:
        assert at_compare.wait(10), "doctor never reached the unit comparison"
        sync_thread.start()
        doctor_thread.join(10)
        sync_thread.join(10)
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()
    assert not doctor_thread.is_alive() and not sync_thread.is_alive()
    assert "error" not in result, result.get("error")
    assert "sync_error" not in result, result.get("sync_error")
    assert result.get("synced") is True
    assert result["report"].state == "GREEN", result["report"].problems


def test_doctor_unknown_when_unit_dir_unreadable(cfg):
    assert units.doctor(cfg, ROLES).state == "RED"            # nothing installed yet = not GREEN
    assert units.doctor(units.Config(**{**cfg.__dict__, "unit_dir": cfg.unit_dir / "x" / "y"}), ROLES).state != "GREEN"


def test_doctor_unit_carries_the_config_it_was_generated_with(cfg):
    cfg.prefix, cfg.plants_slice, cfg.lifeline_slice = "scratch", None, None
    svc = units.render(cfg, ROLES)["scratch-doctor.service"]
    for needle in (f"--unit-dir {cfg.unit_dir}", "--prefix scratch", f"--repo {cfg.repo}",
                   f"--pythonpath {cfg.pythonpath}", "--no-slices"):
        assert needle in svc


def test_path_units_never_create_the_watched_files_as_directories(cfg):
    assert "MakeDirectory" not in "".join(units.render(cfg, ROLES).values())


def test_sync_creates_the_watched_parent_directories_not_the_files(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert (cfg.home / "inbox").is_dir() and (cfg.home / "signals").is_dir()
    assert not (cfg.home / "inbox" / "genome").exists()       # a pre-created inbox would read as mail

def test_sync_registers_doctor_with_a_reoffer_so_its_disposition_recheck_is_serveable(cfg):
    # 2026-12-12: doctor was registered without a reoffer, so yielding.settle could
    # never arm the disposition-doctor recheck wake; signal-coverage flagged the
    # health disposition unserveable and its recheck would have lapsed unserved.
    units.sync(cfg, ROLES, runner=lambda c: None)
    entry = store.registry(cfg.home)["doctor"]
    assert entry["reoffer"] and entry["subscribers"] == ["health"]


def test_sync_self_heals_a_pre_reoffer_doctor_registration(cfg):
    # register() replaces the whole entry: a stale registration lacking reoffer
    # must gain one without losing its subscribers or wake_on.
    store.register(cfg.home, "doctor", max_age=900, subscribers=["health"], wake_on="state")
    units.sync(cfg, ROLES, runner=lambda c: None)
    entry = store.registry(cfg.home)["doctor"]
    assert entry["reoffer"] and entry["subscribers"] == ["health"] and entry["wake_on"] == "state"


def _pin_runner(cfg, content=b"# runner\n"):
    """A pin at ``SITE/runtime/current`` whose release carries ``checks-runner``."""
    release = cfg.home / "releases" / "abc"
    (release / "checks-runner").mkdir(parents=True)
    (release / "checks-runner" / "observer-checks.py").write_bytes(content)
    (cfg.home / "runtime").mkdir(parents=True, exist_ok=True)
    (cfg.home / "runtime" / "current").symlink_to(release)
    return release


def test_sync_links_the_schedule_runner_to_the_pinned_release(cfg):
    _pin_runner(cfg, b"# reviewed\n")
    report = units.sync(cfg, ROLES, runner=lambda c: None)
    link = cfg.home / "checks-runner" / "observer-checks.py"
    assert link.is_symlink()
    assert os.readlink(link) == units.RUNNER_LINK
    assert link.read_bytes() == b"# reviewed\n"          # the bytes the schedule runs are the pin's
    assert report.linked == [str(units.RUNNER_SITE_PATH)]
    assert units.sync(cfg, ROLES, runner=lambda c: None).linked == []    # idempotent


def test_a_hand_copied_runner_is_kept_aside_not_overwritten(cfg):
    _pin_runner(cfg)
    stale = cfg.home / "checks-runner" / "observer-checks.py"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"# stale copy\n")
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert stale.is_symlink()
    aside = list(stale.parent.glob("observer-checks.py.pre-link-*"))
    assert len(aside) == 1 and aside[0].read_bytes() == b"# stale copy\n"


def test_no_pinned_runner_leaves_the_schedule_path_alone(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert not (cfg.home / "checks-runner" / "observer-checks.py").exists()


def test_enable_symlinks_are_not_stale_units(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    wants = cfg.unit_dir / "paths.target.wants"
    wants.mkdir()
    (wants / "mishe-wake-genome.path").symlink_to(cfg.unit_dir / "mishe-wake-genome.path")
    assert units.doctor(cfg, ROLES).state == "GREEN"
    assert units.sync(cfg, ROLES, runner=lambda c: None).removed == []
    assert (wants / "mishe-wake-genome.path").is_symlink()


def test_uninstall_disables_then_removes_only_generated_units(cfg):
    calls = []
    units.sync(cfg, ROLES, runner=lambda c: None)
    (cfg.unit_dir / "android-body-genome.service").write_text("[Unit]\n")
    report = units.sync(cfg, [], uninstall=True, runner=calls.append)
    assert (cfg.unit_dir / "android-body-genome.service").exists()
    assert not [p for p in cfg.unit_dir.rglob("*") if p.is_file() and p.name.startswith("mishe-")]
    disabled = [c for c in calls if "disable" in c]
    assert disabled and any("mishe-wake-genome.path" in " ".join(c) for c in disabled)
    assert any("daemon-reload" in c for c in calls)
    assert "mishe-wake-genome.path" in report.removed


def test_removed_triggers_are_disabled_before_their_files_go(cfg):
    calls = []
    units.sync(cfg, ROLES, runner=lambda c: None)
    units.sync(cfg, ["genome", "health"], runner=calls.append)         # docs dropped
    order = [(" ".join(c)) for c in calls]
    assert any("disable" in c and "mishe-wake-docs.path" in c for c in order)


def test_sync_without_enable_installs_files_but_starts_no_trigger(cfg):
    calls = []
    units.sync(cfg, ROLES, runner=calls.append, enable=False)
    assert (cfg.unit_dir / "mishe-wake-genome.path").exists()
    assert any("daemon-reload" in c for c in calls)
    assert not [c for c in calls if "enable" in c or "start" in c]


def test_sync_enables_the_boot_arm_service_and_marks_the_site_as_installed(cfg):
    calls = []
    units.sync(cfg, ROLES, runner=calls.append)
    assert any(c[-1] == "mishe-arm.service" and "enable" in c for c in calls)
    assert (cfg.home / "units-installed").exists()          # lets `mishe arm` schedule the next-due timer


def test_held_install_and_uninstall_leave_no_installed_marker(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None, enable=False)
    assert not (cfg.home / "units-installed").exists()
    units.sync(cfg, ROLES, runner=lambda c: None)
    units.sync(cfg, [], uninstall=True, runner=lambda c: None)
    assert not (cfg.home / "units-installed").exists()


def test_preserve_marker_sync_keeps_the_site_installed_claim(cfg):
    """Activation syncs with enable=False while existing triggers stay enabled; the marker must stay."""
    units.sync(cfg, ROLES, runner=lambda c: None)
    marker = cfg.home / "units-installed"
    before = marker.read_bytes()
    units.sync(cfg, ROLES, runner=lambda c: None, enable=False, preserve_marker=True)
    assert marker.read_bytes() == before
    # a held sync that did not ask to preserve still revokes the claim
    units.sync(cfg, ROLES, runner=lambda c: None, enable=False)
    assert not marker.exists()


def test_no_systemctl_sync_never_revokes_the_site_installed_claim(cfg):
    """A diagnostic render must not stop due-time arming (2026-11-17 23:41Z regression).

    Health rendered the checkout's units into a scratch dir with
    ``sync --no-systemctl --no-enable``; sync unlinked the live marker, so
    ``runtime_cli.scheduler()`` recorded due times without arming a timer and
    ``next-due-armed`` went RED within five minutes.
    """
    units.sync(cfg, ROLES, runner=lambda c: None)
    assert (cfg.home / "units-installed").exists()
    units.sync(cfg, ROLES, runner=None, enable=False)                  # --no-systemctl --no-enable
    assert (cfg.home / "units-installed").exists()
    units.sync(cfg, [], runner=None, uninstall=True)                   # a held uninstall likewise
    assert (cfg.home / "units-installed").exists()


def test_install_held_then_sync_enables_every_trigger_even_though_files_are_unchanged(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None, enable=False)       # the held install
    calls = []
    report = units.sync(cfg, ROLES, runner=calls.append)              # the start: nothing to write
    assert report.written == []
    enabled = {name for c in calls if "enable" in c for name in c
               if name.endswith((".path", ".timer", "-arm.service"))}
    assert "mishe-wake-genome.path" in enabled and "mishe-doctor.timer" in enabled and "mishe-arm.service" in enabled
    assert (cfg.home / "units-installed").exists()


def test_sync_batches_triggers_into_one_disable_and_one_enable_without_reload(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None)
    calls = []
    units.sync(cfg, ["genome"], runner=calls.append)                  # docs and health dropped
    disables = [c for c in calls if "disable" in c]
    assert len(disables) == 1
    assert "--no-reload" in disables[0]
    assert "mishe-wake-docs.path" in disables[0] and "mishe-wake-health.path" in disables[0]
    enables = [c for c in calls if "enable" in c]
    assert len(enables) == 2                                         # triggers once, arm services once
    assert all("--no-reload" in c for c in enables)
    assert sum(1 for c in calls if "daemon-reload" in c) == 1

def test_sync_enables_boot_arm_before_triggers(cfg):
    # Review finding on release a9e43dec: a failing trigger enable must not skip
    # the boot re-arm (mishe-arm.service). Arms are enabled before triggers so a
    # trigger enable that raises still leaves re-arm enabled.
    calls = []
    units.sync(cfg, ROLES, runner=calls.append)
    enables = [(" ".join(c)) for c in calls if "enable" in c]
    arm_idx = [i for i, c in enumerate(enables) if "mishe-arm.service" in c]
    trig_idx = [i for i, c in enumerate(enables) if ".path" in c or ".timer" in c]
    assert arm_idx, "boot arm service was not enabled"
    assert trig_idx, "no trigger was enabled"
    assert min(arm_idx) < min(trig_idx)


def test_outer_wake_lifetime_covers_both_queue_acquisitions_and_engine(cfg):
    import re
    from mishe_tauftauf import runtime_cli
    svc=units.render(cfg,ROLES)["mishe-wake@.service"]
    lifetime=int(re.search(r"TimeoutStartSec=(\d+)",svc).group(1))
    worst_queue=2*runtime_cli.WAKE_TIMEOUT
    assert lifetime>=worst_queue+runtime_cli.WAKE_TIMEOUT+units.SLACK


def _pin(tmp_path, files):
    pkg = tmp_path / "pin" / "mishe_tauftauf"
    pkg.mkdir(parents=True)
    for name, text in files.items():
        (pkg / name).parent.mkdir(parents=True, exist_ok=True)
        (pkg / name).write_text(text, encoding="utf-8")
    return str(tmp_path / "pin")


def test_pin_import_check_green_when_every_relative_import_resolves(tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from . import b\nfrom .c import x\n",
                          "b.py": "", "c.py": "x = 1\n"})
    assert units._pin_import_problems(pin) == []


def test_pin_import_check_red_on_missing_module_even_when_lazy(tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "def f():\n    from .gone import g\n"})
    problems = units._pin_import_problems(pin)
    assert problems == ["pin a.py: imports missing module gone"]


def test_pin_import_check_red_on_missing_module_inside_a_subpackage(tmp_path):
    # Review of 29e21834+: the scan was top-level only, so a stale subpackage (core/) passed the doctor check.
    pin = _pin(tmp_path, {"__init__.py": "", "core/__init__.py": "", "core/x.py": "from ..gone import g\n"})
    assert units._pin_import_problems(pin) == ["pin core/x.py: imports missing module gone"]


def test_pin_import_check_resolves_parent_relative_imports_from_the_subpackage(tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "b.py": "y = 1\n", "core/__init__.py": "", "core/x.py": "from ..b import y\nfrom .. import b\n"})
    assert units._pin_import_problems(pin) == []


def test_pin_import_check_red_when_a_relative_import_escapes_the_package(tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from ... import outside\n"})
    assert units._pin_import_problems(pin) == ["pin a.py: relative import escapes the package"]


def test_pin_import_check_red_when_package_absent(tmp_path):
    assert units._pin_import_problems(str(tmp_path / "nowhere")) != []


def test_doctor_red_when_pin_is_missing_a_module_the_units_run(cfg, tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .gone import g\n"})
    cfg = units.Config(**{**cfg.__dict__, "pythonpath": pin})
    units.sync(cfg, ROLES, runner=lambda c: None)
    report = units.doctor(cfg, ROLES)
    assert report.state == "RED" and any("gone" in p for p in report.problems)


def _wrapper(home, pin):
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "bin" / "mishe-tauftauf").write_text(
        f"#!/bin/sh\nexport PYTHONPATH={pin}\nexec python -m mishe_tauftauf \"$@\"\n", encoding="utf-8")


def test_wrapper_pin_red_when_wrapper_pin_misses_a_module(cfg, tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .gone import g\n"})
    _wrapper(cfg.home, pin)
    assert units._wrapper_pin_problems(cfg.home) == ["wrapper pin a.py: imports missing module gone"]


def test_wrapper_pin_green_when_wrapper_pin_is_complete(cfg, tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from . import b\n", "b.py": ""})
    _wrapper(cfg.home, pin)
    assert units._wrapper_pin_problems(cfg.home) == []


def test_wrapper_pin_red_when_wrapper_missing_or_unpinned(cfg):
    (cfg.home / "bin" / "mishe-tauftauf").unlink()
    assert units._wrapper_pin_problems(cfg.home) != []
    (cfg.home / "bin" / "mishe-tauftauf").write_text("#!/bin/sh\nexec python\n", encoding="utf-8")
    assert units._wrapper_pin_problems(cfg.home) == ["wrapper mishe-tauftauf: exports no PYTHONPATH pin"]


def test_doctor_red_when_operator_wrapper_pin_is_stale_but_units_match(cfg, tmp_path):
    _wrapper(cfg.home, _pin(tmp_path, {"__init__.py": "", "a.py": "from .gone import g\n"}))
    units.sync(cfg, ROLES, runner=lambda c: None)
    report = units.doctor(cfg, ROLES)
    assert report.state == "RED" and any("gone" in p for p in report.problems)


def test_wrapper_pin_reuse_matches_the_same_directory_across_spellings(cfg, tmp_path):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .gone import g\n"})
    link = tmp_path / "pin-link"
    link.symlink_to(tmp_path / "pin", target_is_directory=True)   # the resolved-release spelling
    _wrapper(cfg.home, str(link))
    # doctor already scanned tmp_path/pin as the units pin: the same directory is
    # reused, not rescanned, whatever spelling the wrapper exports.
    reuse = units._wrapper_pin_problems(cfg.home, known={pin: ["pin a.py: imports missing module gone"]})
    assert reuse == ["wrapper pin a.py: imports missing module gone"]
    fresh = units._wrapper_pin_problems(cfg.home, known={str(tmp_path / "other-pin"): []})
    assert fresh == ["wrapper pin a.py: imports missing module gone"]   # a different directory is still scanned


def test_doctor_scans_the_pin_once_when_the_wrapper_names_the_same_directory(cfg, tmp_path, monkeypatch):
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from . import b\n", "b.py": ""})
    link = tmp_path / "pin-link"
    link.symlink_to(tmp_path / "pin", target_is_directory=True)
    _wrapper(cfg.home, str(link))
    cfg = units.Config(**{**cfg.__dict__, "pythonpath": pin})
    units.sync(cfg, ROLES, runner=lambda c: None)
    real, seen = units._pin_import_problems, []
    monkeypatch.setattr(units, "_pin_import_problems",
                        lambda p: (seen.append(p), real(p))[1])
    report = units.doctor(cfg, ROLES)
    assert report.state == "GREEN", report.problems
    assert len(seen) == 1, seen      # units pin and wrapper pin are one scan, not two


def test_pin_import_check_reuses_a_parse_until_the_file_changes(tmp_path, monkeypatch):
    # Doctor scans one pin several times per process; a cached parse must survive across
    # calls but never stand in for a rewritten file (the cache key is the file's stat).
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .b import helper\n", "b.py": "def helper():\n    pass\n"})
    parses = []
    real = units.ast.parse
    monkeypatch.setattr(units.ast, "parse", lambda *a, **k: (parses.append(a), real(*a, **k))[1])
    assert units._pin_import_problems(pin) == []
    first = len(parses)
    assert first == 3 and units._pin_import_problems(pin) == []
    assert len(parses) == first          # unchanged files are not reparsed
    (tmp_path / "pin" / "mishe_tauftauf" / "b.py").write_text("x = 1\n")
    assert units._pin_import_problems(pin) == ["pin a.py: b does not define helper"]
    assert len(parses) == first + 1      # only the rewritten file is reparsed

def test_pin_import_check_accepts_a_name_the_package_init_exports_but_still_flags_a_missing_one(tmp_path):
    # Independent review of moving-pin: `from . import NAME` may name something __init__.py defines or imports, not only a module.
    pin = _pin(tmp_path, {"__init__.py": "VERSION = '1'\nfrom .b import helper\ndef util():\n    return 1\n",
                          "b.py": "def helper():\n    return 2\n",
                          "a.py": "from . import VERSION, util, helper\n"})
    assert units._pin_import_problems(pin) == []
    pin2 = _pin(tmp_path / "other", {"__init__.py": "VERSION = '1'\n", "a.py": "from . import VERSION, nothing_here\n"})
    assert units._pin_import_problems(pin2) == ["pin a.py: imports missing module nothing_here"]


def test_pin_import_check_flags_a_symbol_the_existing_module_lacks_but_not_dynamic_or_conditional_ones(tmp_path):
    # Independent review of the moving-pin delivery: a stale pin can lack a SYMBOL of an existing module, not only the module.
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .foo import present, absent\nfrom .cond import maybe\nfrom .dyn import anything\nfrom .star import thing\nfrom .pkg import sub\n",
                          "foo.py": "def present():\n    pass\n",
                          "cond.py": "try:\n    import x as maybe\nexcept ImportError:\n    maybe = None\n",
                          "dyn.py": "def __getattr__(name):\n    return 1\n",
                          "star.py": "from os.path import *\n",
                          "pkg/__init__.py": "", "pkg/sub.py": ""})
    assert units._pin_import_problems(pin) == ["pin a.py: foo does not define absent"]


def test_pin_import_check_never_reports_a_name_it_cannot_decide(tmp_path):
    # Review of the moving-pin delivery: a name bound inside a top-level match or a type alias must not make a usable pin RED,
    # a module that builds its namespace at run time is undecidable, and a name that is really absent is still reported.
    # The `type` statement is 3.12 syntax, so on older interpreters the same name is bound with a plain assignment: the module must
    # parse on every interpreter CI runs, otherwise the pin is reported UNKNOWN (unreadable) and the missing-name check never runs.
    type_alias = "type Alias = int\n" if sys.version_info >= (3, 12) else "Alias = int\n"
    pin = _pin(tmp_path, {"__init__.py": "", "a.py": "from .m import viaMatch, Alias\nfrom .m import missing_for_real\n",
                          "m.py": "import sys\nmatch sys.platform:\n    case 'linux':\n        viaMatch = 1\n    case _:\n        viaMatch = 2\n" + type_alias})
    assert units._pin_import_problems(pin) == ["pin a.py: m does not define missing_for_real"]
    # A module an interpreter genuinely cannot parse is UNKNOWN for that module and never makes a name look missing.
    broken = _pin(tmp_path / "broken", {"__init__.py": "", "a.py": "from .m import anything\n", "m.py": "def (:\n"})
    assert units._pin_import_problems(broken) == ["pin m.py: unreadable (SyntaxError)"]
    dyn = _pin(tmp_path / "dyn", {"__init__.py": "", "a.py": "from .m import anything\n", "m.py": "globals()['anything'] = 1\n"})
    assert units._pin_import_problems(dyn) == []


def test_loaded_site_service_names_keeps_loaded_site_services_and_drops_the_rest():
    listing = (
        "mishe-wake@.service        loaded active running\n"
        "mishe-producer-host-capacity.service loaded inactive dead\n"
        "mishe-doctor.service      loaded active waiting\n"
        "mishe-cleaner-recovered.service not-found inactive dead\n"
        "● mishe-failed@mishe-doctor.service.service not-found inactive dead\n"
        "mishe-doctor.timer        loaded active waiting\n"
        "\n"
        "other.service             loaded active running\n"
    )
    assert units.loaded_site_service_names(listing, "mishe-") == [
        "mishe-producer-host-capacity.service", "mishe-doctor.service"]
    assert units.loaded_site_service_names("", "mishe-") == []


def test_wake_failure_signals_do_not_retrigger_wakes(cfg):
    # 2026-11-10: health and genome re-fired each other through failed-mishe-wake-*-service signals and hit StartLimitBurst.
    store.register(cfg.home, "failed-mishe-wake-genome-service", max_age=604800, subscribers=["health"])
    store.register(cfg.home, "failed-mishe-wake-health-service", max_age=604800, subscribers=["genome"])
    store.register(cfg.home, "failed-mishe-producer-ci-service", max_age=604800, subscribers=["genome"])
    files = units.render(cfg, ROLES, resolvers={"mishe-producer-ci.service": "genome"})
    health = files["mishe-wake-health.path"]
    genome = files["mishe-wake-genome.path"]
    assert "failed-mishe-wake-genome-service" not in health
    assert "failed-mishe-wake-health-service" not in genome
    assert "failed-mishe-producer-ci-service" in genome          # producer failures still trigger their subscribers
    assert f"PathChanged={cfg.home}/signals/ci.json" in genome   # ordinary subscriptions unaffected


def test_failure_signal_watch_follows_effective_resolver_not_stale_subscriber(cfg):
    """_onboard re-points an old failure signal after sync; render must already match that role.

    2026-12-26 01:09Z: rtail's 01:06Z promotion sync watched failed-rtail-doctor-service under
    the stored subscriber operator, then clear_recovered -> failure._onboard re-pointed it to the
    undeclared-role fallback genome, and doctor looped RED on path-unit drift until a resync.
    """
    store.register(cfg.home, "failed-mishe-doctor-service", max_age=604800, subscribers=["operator"])
    incident = cfg.home / "work" / "incidents"
    incident.mkdir(parents=True, exist_ok=True)
    (incident / "failed-mishe-doctor-service.json").write_text(
        '{"unit": "mishe-doctor.service"}', encoding="utf-8")
    # Roles without health/steward/genome: failure.resolver_role falls back to genome (undeclared),
    # so nobody can watch it even while the stored subscriber still names a declared role.
    files = units.render(cfg, ["docs", "operator"], resolvers={})
    assert "failed-mishe-doctor-service" not in files["mishe-wake-operator.path"]
    assert "failed-mishe-doctor-service" not in files["mishe-wake-docs.path"]
    # After _onboard re-points the subscriber to genome, the rendered units are unchanged.
    store.register(cfg.home, "failed-mishe-doctor-service", max_age=604800, subscribers=["genome"])
    assert files == units.render(cfg, ["docs", "operator"], resolvers={})
    # With an explicit resolver naming a declared role, that role watches it.
    files = units.render(cfg, ["docs", "operator"], resolvers={"mishe-doctor.service": "docs"})
    assert "failed-mishe-doctor-service" in files["mishe-wake-docs.path"]
    assert "failed-mishe-doctor-service" not in files["mishe-wake-operator.path"]


def test_wake_failure_filter_follows_configured_prefix(cfg):
    # The filter must match the generated failure names for any prefix, not only the default one.
    import dataclasses
    scratch = dataclasses.replace(cfg, prefix="scratch")
    store.register(cfg.home, "failed-scratch-wake-genome-service", max_age=604800, subscribers=["health"])
    store.register(cfg.home, "failed-mishe-wake-genome-service", max_age=604800, subscribers=["health"])
    files = units.render(scratch, ROLES)
    health = files["scratch-wake-health.path"]
    assert "failed-scratch-wake-genome-service" not in health
    assert "failed-mishe-wake-genome-service" in health  # another prefix's signal is an ordinary subscription


def _review_backlog():
    return ([units.Producer(name="review-backlog", command=["/bin/true"], every_seconds=600, timeout=45)],
            {"mishe-producer-review-backlog.service": "genome"})


def test_a_declared_units_failure_signal_is_watched_before_it_first_fails(cfg):
    # 2026-11-17 22:38:53Z live: the activation's sync wrote mishe-wake-genome.path at 22:38, the
    # review-backlog producer it had just declared failed 4 s later and registered
    # failed-mishe-producer-review-backlog-service for genome. The generated path unit went stale from
    # that second on (doctor RED 22:39:16, which woke health for a drift its own plant had caused), because
    # the watched list came only from signals that already existed. The resolver of a declared unit is
    # known when the units are generated, so the line can be there before the first failure.
    producers, resolvers = _review_backlog()
    files = units.render(cfg, ROLES, producers=producers, resolvers=resolvers)
    line = f"PathChanged={cfg.home}/signals/failed-mishe-producer-review-backlog-service.json"
    assert line in files["mishe-wake-genome.path"]
    assert line not in files["mishe-wake-health.path"]


def test_the_first_failure_of_a_declared_unit_does_not_stale_the_generated_units(cfg):
    producers, resolvers = _review_backlog()
    units.sync(cfg, ROLES, producers=producers, resolvers=resolvers, runner=lambda c: None)
    report = units.doctor(cfg, ROLES, producers=producers, resolvers=resolvers)
    assert report.state == "GREEN" and report.problems == []
    store.register(cfg.home, "failed-mishe-producer-review-backlog-service", max_age=604800,
                   subscribers=["genome"])            # what failure.report does on that first failure
    report = units.doctor(cfg, ROLES, producers=producers, resolvers=resolvers)
    assert report.problems == []                      # no drift, so no doctor RED and no wake


def test_a_declared_units_failure_is_watched_under_the_default_resolver(cfg):
    # A site without resolvers.generated.json falls back to the default resolver (health), which must
    # watch the names too: the fallback is the same one failure.resolver_role applies at registration.
    producers = [units.Producer(name="plain", command=["/bin/true"], every_seconds=600, timeout=45)]
    files = units.render(cfg, ROLES, producers=producers)
    line = f"PathChanged={cfg.home}/signals/failed-mishe-producer-plain-service.json"
    assert line in files["mishe-wake-health.path"]
    assert "failed-mishe-producer-plain-service" not in files["mishe-wake-genome.path"]


def test_senses_path_triggers_go_through_a_debounce_that_starts_the_wake_once(cfg):
    files = units.render(cfg, ["senses", "genome"])
    debounce = files["mishe-wake-debounce-senses.service"]
    assert "wake-debounce senses --window 120" in debounce
    assert "ExecStopPost" not in debounce                  # the debounce starts the wake itself, after spacing
    assert "PYTHONPATH=" in debounce and "WorkingDirectory=" in debounce  # pinned, like the wake unit
    assert "Unit=mishe-wake-debounce-senses.service" in files["mishe-wake-senses.path"]
    assert "Unit=mishe-wake@senses.service" not in files["mishe-wake-senses.path"]
    # Every role is coalesced, genome included: its path trigger goes through its own debounce unit.
    assert "Unit=mishe-wake-debounce-genome.service" in files["mishe-wake-genome.path"]
    assert "Unit=mishe-wake@genome.service" not in files["mishe-wake-genome.path"]


def test_network_path_triggers_are_coalesced_like_health(cfg):
    # DM bursts to network (2026-11-12 13:34-13:38Z) started one wake per touch and hit StartLimitBurst=3.
    files = units.render(cfg, ["network", "genome"])
    debounce = files["mishe-wake-debounce-network.service"]
    assert "wake-debounce network --window 120" in debounce
    assert "ExecStopPost" not in debounce
    assert "Unit=mishe-wake-debounce-network.service" in files["mishe-wake-network.path"]
    assert "Unit=mishe-wake@network.service" not in files["mishe-wake-network.path"]
    assert "Unit=mishe-wake-debounce-genome.service" in files["mishe-wake-genome.path"]


def test_health_path_triggers_are_coalesced_like_senses(cfg):
    files = units.render(cfg, ["health", "genome"])
    debounce = files["mishe-wake-debounce-health.service"]
    assert "wake-debounce health --window 120" in debounce
    assert "ExecStopPost" not in debounce
    assert "Unit=mishe-wake-debounce-health.service" in files["mishe-wake-health.path"]
    assert "Unit=mishe-wake-debounce-genome.service" in files["mishe-wake-genome.path"]


def test_a_flip_stop_of_the_debounce_is_not_a_failure(cfg):
    # 2026-11-17 12:00:41Z: the root-migration quiesce stops 'mishe-wake-debounce-*.service'; each
    # deliberate SIGTERM read as "Failed with result 'signal'", fired OnFailure and minted a RED
    # failed-mishe-wake-debounce-<role> for an intended stop (health, field-review and genome at
    # once). The stop must be quiet, but a TimeoutStartSec kill and an OOM SIGKILL stay failures.
    debounce = units.render(cfg, ["health"])["mishe-wake-debounce-health.service"]
    assert "SuccessExitStatus=SIGTERM" in debounce
    assert "OnFailure=mishe-failed@%n.service" in debounce


def test_every_role_gets_a_coalescing_window_with_the_default_length(cfg):
    # DM 300343 (c): a burst of path triggers for any role must start its wake once, not once per touch.
    from mishe_tauftauf.units import WAKE_DEBOUNCE_DEFAULT_SECONDS, wake_debounce_seconds
    files = units.render(cfg, ["genome", "observer", "health"])
    assert wake_debounce_seconds("observer") == WAKE_DEBOUNCE_DEFAULT_SECONDS == 120
    assert "wake-debounce observer --window 120" in files["mishe-wake-debounce-observer.service"]
    for role in ("genome", "observer"):
        assert f"Unit=mishe-wake-debounce-{role}.service" in files[f"mishe-wake-{role}.path"]
        assert f"Unit=mishe-wake@{role}.service" not in files[f"mishe-wake-{role}.path"]


def test_the_speaker_coalescing_window_is_short_for_a_room_conversation(cfg):
    from mishe_tauftauf.units import wake_debounce_seconds
    from mishe_tauftauf.wake import INTERACTIVE_DEBOUNCE_LINGER_SECONDS
    files = units.render(cfg, ["speaker", "genome"])
    assert wake_debounce_seconds("speaker") == 5
    assert "wake-debounce speaker --window 5" in files["mishe-wake-debounce-speaker.service"]
    assert f"--linger {int(INTERACTIVE_DEBOUNCE_LINGER_SECONDS)}" in files["mishe-wake-debounce-speaker.service"]
    assert "wake-debounce genome --window 120" in files["mishe-wake-debounce-genome.service"]
    assert "--linger" not in files["mishe-wake-debounce-genome.service"]


def test_producer_unit_for_signal_round_trips_or_is_none():
    # the derived unit is accepted only when signal_name maps it back to the signal, so a lossy name names no unit
    assert units.producer_unit_for_signal("failed-mishe-producer-work-trial-service") == "mishe-producer-work-trial.service"
    assert units.signal_name("mishe-producer-work-trial.service") == "failed-mishe-producer-work-trial-service"
    assert units.producer_unit_for_signal("failed-mishe-producer-work.trial-service") is None
    assert units.producer_unit_for_signal("failed-mishe-wake-docs-service") is None
    assert units.producer_unit_for_signal("failed-mishe-producer-X-service") is None


def test_sync_reloads_systemd_once_not_once_per_enabled_trigger(cfg):
    units.sync(cfg, ROLES, runner=lambda c: None, enable=False)       # the held install
    calls = []
    units.sync(cfg, ROLES, runner=calls.append)                       # nothing to write, all enabled
    reloads = [c for c in calls if "daemon-reload" in c]
    enables = [c for c in calls if "enable" in c]
    assert len(reloads) == 1
    assert enables and all("--no-reload" in c for c in enables)


def test_live_review_retry_units_reads_only_units_that_will_still_fire():
    # 2026-11-17 live: record 2c6380ae kept only "scheduled in 1800s" while its
    # transient timer still waited. The record cannot tell that from a lost unit,
    # so the retry scan asks the manager; --all lists stopped units too, and only
    # an active one means the rung still exists. The name also says whether the
    # rung is a pending timer or a review running now.
    listing = (
        "mishe-release-review-retry-2c6380ae6925-1794914557.timer loaded active waiting A timer\n"
        "mishe-release-review-retry-aaaaaaaaaaaa-1794914557.timer loaded inactive dead A timer\n"
        "mishe-release-review-retry-bbbbbbbbbbbb-1794914557.service loaded activating start A service\n"
        "mishe-release-review-cccccccccccc-123456789abc.service loaded active running A service\n")

    class Answered:
        stdout = listing
        returncode = 0

    assert units.live_review_retry_units(run=lambda argv, **kw: Answered()) == {
        "2c6380ae6925": {"timers": ("mishe-release-review-retry-2c6380ae6925-1794914557.timer",),
                         "services": ()},
        "bbbbbbbbbbbb": {"timers": (),
                         "services": ("mishe-release-review-retry-bbbbbbbbbbbb-1794914557.service",)},
        "cccccccccccc": {"timers": (),
                         "services": ("mishe-release-review-cccccccccccc-123456789abc.service",)},
    }

    def broken(argv, **kw):
        raise OSError("no systemd")

    # A manager that cannot answer is not evidence of a live unit: the scan falls
    # back to re-arming, never to silence.
    assert units.live_review_retry_units(run=broken) == {}


def test_timer_period_inside_the_host_start_budget_is_clear():
    # 2026-11-21: a 60 s dispatch timer hit start-limit-hit under burst 3 per 300 s (about every other tick).
    # 120 s gives at most three starts per window, which the budget allows.
    assert units.start_budget_violation(120) is None
    assert units.start_budget_violation(300) is None


def test_timer_period_that_exceeds_the_host_start_budget_is_reported():
    reason = units.start_budget_violation(60)
    assert reason is not None and "6 times" in reason and "allows 3" in reason
    assert units.start_budget_violation(100) is not None
    assert units.start_budget_violation(60, burst=6) is None

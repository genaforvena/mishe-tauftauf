"""End to end through the CLI with a fake `claude` binary on PATH."""
import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from mishe_tauftauf import cli as _cli, engine_omp, intentions, owed, runtime_cli, signal_store as store

FAKE_CLAUDE = """#!/bin/sh
cat > "$MISHE_SEED_HOME/engine-saw-prompt.txt"
echo '{"usage":{"input_tokens":1,"output_tokens":1}}'
if [ -z "$FAKE_NO_YIELD" ]; then
  echo "new wall from fake" | "$PYBIN" -m mishe_tauftauf yield --result changed --again 30m
fi
"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    home = tmp_path / "site"
    (home / "charters").mkdir(parents=True)
    (home / "charters" / "genome.md").write_text("I am genome.")
    # every duty resolver in this checkout's duties.json must be a declared role
    resolvers = {d["resolver"] for d in json.loads((Path(__file__).resolve().parents[1] / "duties.json").read_text())["duties"]}
    for other in sorted(resolvers - {"genome"}):
        (home / "charters" / f"{other}.md").write_text(other)
    (home / "walls").mkdir()
    (home / "walls" / "genome.md").write_text("OLD WALL")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude = bindir / "claude"
    claude.write_text(FAKE_CLAUDE)
    claude.chmod(claude.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("PYBIN", sys.executable)
    monkeypatch.setenv("PYTHONPATH", str(Path(runtime_cli.__file__).parents[1]))
    monkeypatch.setenv("MISHE_SEED_HOME", str(home))
    monkeypatch.delenv("MISHE_ROLE", raising=False)
    # doctor checks the operator wrapper's pin; a healthy site has one exporting this checkout's src.
    wrapper_bin = home / "bin"
    wrapper_bin.mkdir()
    wrapper = wrapper_bin / "mishe-tauftauf"
    wrapper.write_text(
        "#!/bin/sh\n"
        f"export PYTHONPATH={Path(runtime_cli.__file__).parents[1]}\n"
        'exec python3 -m mishe_tauftauf "$@"\n')
    wrapper.chmod(0o755)
    return home


def cli(*argv):
    return _cli.main(list(argv))


def test_signal_register_observe_and_inbox(site, tmp_path, capsys):
    store.register(site, "budget", max_age=10 ** 9, subscribers=[])
    store.observe(site, "budget", "GREEN", now=time.time(), source="t")
    assert cli("signal", "register", "ci", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(tmp_path / "units"), "--no-systemctl") == 0
    assert cli("signal", "observe", "ci", "RED", "--source", "t", "--reason", "3 checks failed") == 0
    assert owed.check(site, "genome", now=__import__("time").time()).reasons == ["signal:ci"]
    assert store.read(site, "ci", now=__import__("time").time()).reason == "3 checks failed"


def test_signal_show_prints_words_not_the_dataclass(site, capsys):
    """A person reads this: value, age, source, event and the merged cause, never an epoch or `Signal(...)`.

    The event is the occurrence behind the reading: a pin signal's VERIFIED otherwise looks the
    same for every promoted pin, and a reader cannot tell which delivery it describes.
    """
    cli("signal", "register", "ci", "--max-age", "900")
    cli("signal", "observe", "ci", "GREEN", "--source", "probe")
    cli("signal", "observe", "ci", "GREEN", "--source", "probe", "--event", "next")
    (site / "signals" / "ci.cause").write_text(json.dumps({"reason": "3 open PRs"}))
    capsys.readouterr()
    assert cli("signal", "show", "ci") == 0
    out = capsys.readouterr().out
    assert out.startswith("ci: GREEN (OK), observed ")
    assert "ago), from probe (next) - 3 open PRs" in out
    assert "Signal(" not in out and "observed_at" not in out
    cli("signal", "observe", "ci", "GREEN", "--source", "probe")
    capsys.readouterr()
    assert cli("signal", "show", "ci") == 0
    assert "from probe\n" in capsys.readouterr().out


def test_signal_show_names_the_active_disposition(site, capsys):
    """A dispositioned RED stays RED, but show also names who answered it and until when."""
    import time
    from mishe_tauftauf import dispositions
    cli("signal", "register", "gpu-free", "--max-age", "900")
    cli("signal", "observe", "gpu-free", "RED", "--source", "probe", "--reason", "free 2671 MiB")
    capsys.readouterr()
    assert cli("signal", "show", "gpu-free") == 0
    assert "disposition:" not in capsys.readouterr().out
    dispositions.set_disposition(site, "gpu-free", "known", "operator", "measured cause", ttl=3600, now=time.time())
    assert cli("signal", "show", "gpu-free") == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("gpu-free: RED (OK)")
    assert "disposition: known, owner operator, recheck " in out and "measured cause" in out
    dispositions.set_disposition(site, "gpu-free", "known", "operator", "expired cause", ttl=1, now=time.time() - 10)
    assert cli("signal", "show", "gpu-free") == 0
    out = capsys.readouterr().out
    assert "disposition:" not in out and "expired cause" not in out


def test_signal_show_edges_prints_the_transition_that_woke_a_late_wake(site, capsys):
    """A wake triggered by an edge that recovered before it ran needs the stored history.

    Here RED -> GREEN stands for the real plant-cpu-throttle case: RED 13:51:30Z,
    GREEN 13:53:47Z, wake at 14:08:45Z whose dossier showed only GREEN.
    """
    cli("signal", "register", "cpu", "--max-age", "900")
    cli("signal", "observe", "cpu", "GREEN", "--source", "probe")
    cli("signal", "observe", "cpu", "RED", "--source", "probe", "--reason", "bound 62%")
    cli("signal", "observe", "cpu", "GREEN", "--source", "probe")
    capsys.readouterr()
    assert cli("signal", "show", "cpu") == 0
    plain = capsys.readouterr().out
    assert "edge(s)" not in plain and "bound 62%" not in plain
    assert cli("signal", "show", "cpu", "--edges", "2") == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("cpu: GREEN (OK), observed ")
    assert "last 2 of 3 edge(s):" in out
    red_i = next(i for i, line in enumerate(lines) if " RED (rev " in line)
    green_i = next(i for i, line in enumerate(lines) if i > 1 and " GREEN (rev " in line)
    assert red_i < green_i
    assert "- bound 62%" in lines[red_i]
    cli("signal", "register", "fresh", "--max-age", "900")
    capsys.readouterr()
    assert cli("signal", "show", "fresh", "--edges", "1") == 0
    assert "no stored edges" in capsys.readouterr().out


def test_edge_runs_counts_red_through_unknown_and_the_open_run():
    """Tallied by hand, a RED run ends at the next healthy edge -- not at UNKNOWN.

    UNKNOWN is "not measured", not recovery (the rule ``turn_at`` uses), so an
    unreadable probe inside an incident must not split it into two shorter runs;
    and the last run is still open, so its time counts to ``now``.
    """
    rows = [{"at": 100.0, "state": "OK", "value": "GREEN"},
            {"at": 160.0, "state": "OK", "value": "RED", "reason": "bound 62%"},
            {"at": 220.0, "state": "UNKNOWN", "value": None},
            {"at": 280.0, "state": "OK", "value": "GREEN"},
            {"at": 340.0, "state": "OK", "value": "RED", "reason": "bound 70%"}]
    runs = runtime_cli.edge_runs(rows)
    assert [(r["unhealthy"], r["start"], r["seconds"]) for r in runs] == [
        (False, 100.0, 60.0), (True, 160.0, 120.0), (False, 280.0, 60.0), (True, 340.0, None)]
    assert runs[1]["reason"] == "bound 62%"
    text = runtime_cli.edge_runs_text(runs, now=400.0)
    assert "2 unhealthy run(s), 3m in total" in text
    assert "unhealthy since 00:05:40Z (1m)" in text
    assert "healthy since 00:04:40Z (2m)" in runtime_cli.edge_runs_text(
        runtime_cli.edge_runs(rows[:4]), now=400.0)


def test_edge_runs_text_names_the_longest_run_not_only_the_total():
    """A flap count plus a total hid a day-long hold (gpu-free 2026-12-22).

    The summary read "166 unhealthy run(s), 70.30h in total" while one neighbour
    run was 19.0 h of it. The longest closed run is named with its start, length
    and reason; a single run is not repeated as "longest" beside the open line.
    """
    rows = [{"at": 100.0, "state": "OK", "value": "RED", "reason": "short 10m"},
            {"at": 700.0, "state": "OK", "value": "GREEN"},
            {"at": 760.0, "state": "OK", "value": "RED", "reason": "long 2h"},
            {"at": 7960.0, "state": "OK", "value": "GREEN"},
            {"at": 8020.0, "state": "OK", "value": "RED", "reason": "open"}]
    text = runtime_cli.edge_runs_text(runtime_cli.edge_runs(rows), now=8080.0)
    assert "longest 2.00h from 01-01 00:12Z - long 2h" in text
    one = runtime_cli.edge_runs_text(runtime_cli.edge_runs(rows[4:]), now=8080.0)
    assert "longest" not in one
    assert "unhealthy since 02:13:40Z (1m)" in one


def test_wake_with_nothing_owed_does_not_start_the_engine(site):
    assert cli("wake", "genome") == 0
    assert not (site / "engine-saw-prompt.txt").exists()


def test_wake_dry_run_names_the_configured_engine_and_argv_without_starting(site, capsys):
    """The question after writing engines/ROLE.json is 'which model would the next wake use?'

    A dry run answers it with the argv built for that engine file, and changes nothing:
    no prompt is written, no dispatch record and no cursor advance.
    """
    engines_dir = site / "engines"
    engines_dir.mkdir()
    (engines_dir / "genome.json").write_text(json.dumps({"engine": "omp", "model": "provider/model"}))
    owed.touch_inbox(site, "genome")
    capsys.readouterr()

    assert cli("wake", "genome", "--dry-run") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["would"] == "run" and plan["owed"] == ["inbox"]
    assert plan["engine"]["engine"] == "omp" and plan["engine"]["model"] == "provider/model"
    assert plan["engine"]["argv"][:4] == ["omp", "--config", str(engine_omp.overlay_file()), "--print"]
    assert plan["engine"]["argv"][plan["engine"]["argv"].index("--model") + 1] == "provider/model"
    assert not (site / "engine-saw-prompt.txt").exists()
    assert owed.check(site, "genome", now=__import__("time").time()).reasons == ["inbox"]


def test_wake_dry_run_with_nothing_owed_says_skip(site, capsys):
    capsys.readouterr()
    assert cli("wake", "genome", "--dry-run") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan == {"role": "genome", "home": str(site), "owed": [], "held": None, "engine": None,
                    "would": "skip", "detail": "nothing owed"}



def test_wake_dry_run_routed_role_names_the_candidate_admission_would_pick(site, capsys, monkeypatch):
    """A routed role's dry run reports the candidate the live router would choose now, not a file.

    The choice is the same read-only admission `engine router choose` prints, so the two
    answers cannot disagree; a routed role has no engines/ROLE.json to fall back to.
    """
    from mishe_tauftauf import engine_router
    (site / "engine").mkdir()
    (site / "engine" / "routes.json").write_text(json.dumps({"version": 1, "roles": {
        "genome": [{"engine": "omp", "model": "provider/model", "free": True}],
    }}))
    monkeypatch.setattr(engine_router, "credential_available", lambda _model, _env=None: True)
    owed.touch_inbox(site, "genome")
    capsys.readouterr()

    assert cli("wake", "genome", "--dry-run") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["would"] == "run" and plan["engine"]["routed"] is True
    assert plan["engine"]["key"] == "omp:provider/model:-"
    assert plan["engine"]["argv"][:4] == ["omp", "--config", str(engine_omp.overlay_file()), "--print"]
    assert plan["engine"]["trail"][-1]["verdict"] == "eligible"


def test_wake_without_an_available_model_waits_without_starting_engine(site):
    (site / "engine").mkdir()
    (site / "engine" / "routes.json").write_text(json.dumps({"version": 1, "roles": {
        "genome": [{"engine": "omp", "model": "provider/model", "account": "missing"}],
    }}))
    owed.touch_inbox(site, "genome")

    assert cli("wake", "genome") == 0
    assert not (site / "engine-saw-prompt.txt").exists()
    assert not list((site / "wakes").glob("wake-genome-*.prompt.md"))
    assert [item["id"] for item in intentions.list_(site, "genome")] == ["engine-wait"]
    assert owed.check(site, "genome", now=__import__("time").time()).reasons == ["inbox"]



def test_wake_runs_claude_headless_and_yield_lands(site):
    owed.touch_inbox(site, "genome")
    assert cli("wake", "genome") == 0
    assert "I am genome." in (site / "engine-saw-prompt.txt").read_text()
    assert (site / "walls" / "genome.md").read_text().startswith("new wall from fake")
    assert "again" in [i["id"] for i in intentions.list_(site, "genome")]
    assert owed.check(site, "genome", now=__import__("time").time()).reasons == []


def test_wake_without_yield_exits_nonzero_and_leaves_unknown(site, monkeypatch):
    monkeypatch.setenv("FAKE_NO_YIELD", "1")
    owed.touch_inbox(site, "genome")
    assert cli("wake", "genome") == 3


def test_hold_blocks_wake(site):
    owed.touch_inbox(site, "genome")
    assert cli("hold", "on", "--reason", "owner") == 0
    assert cli("wake", "genome") == 0 and not (site / "engine-saw-prompt.txt").exists()
    assert cli("hold", "off") == 0


def test_hold_on_needs_a_reason(site):
    assert cli("hold", "on") == 2
    assert cli("hold", "on", "--reason", "held") == 2
    assert not (site / "hold").exists()
    assert cli("hold", "on", "--reason", "operator: migration window 16:00-16:10") == 0
    text = (site / "hold").read_text()
    assert text.startswith("operator: migration window 16:00-16:10\n")
    assert "writer: uid=" in text
    assert cli("hold", "off") == 0


def test_hold_on_records_the_invoking_wake(site, monkeypatch):
    monkeypatch.setenv("MISHE_ROLE", "health")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-health-123")
    monkeypatch.setenv("INVOCATION_ID", "inv-456")
    assert cli("hold", "on", "--reason", "maintenance") == 0
    text = (site / "hold").read_text()
    assert text.startswith("maintenance\nwriter: ")
    assert "role=health" in text
    assert "wake=wake-health-123" in text
    assert "invocation=inv-456" in text
    assert "uid=" in text
    assert cli("hold", "off") == 0


def test_yield_outside_a_wake_is_refused(site):
    assert cli("yield", "--result", "changed") == 2


def _healthy_root_fs_probe(site, units_dir, monkeypatch):
    """Doctor's root-fs probe check must see this fixture, not the host's systemd unit or operator sample."""
    import json
    import time
    from mishe_tauftauf import release_promotion
    (site / "operator").mkdir(exist_ok=True)
    (site / "operator" / "dual-probe.jsonl").write_text(json.dumps({"at": time.time(), "event": "minute"}) + "\n")
    monkeypatch.setattr(release_promotion, "_probe_fields", lambda **kw: {
        "FragmentPath": str(units_dir / release_promotion.DUAL_PROBE), "ActiveState": "active"})


def test_sync_then_doctor_green_and_meta_signal_fresh(site, tmp_path, monkeypatch):
    units_dir = tmp_path / "units"
    assert cli("sync", "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert (units_dir / "mishe-wake-genome.path").exists()
    _healthy_root_fs_probe(site, units_dir, monkeypatch)
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    sig = store.read(site, "doctor", now=__import__("time").time())
    assert (sig.state, sig.value) == ("OK", "GREEN")


def test_doctor_red_on_drift_exits_nonzero_and_records_red(site, tmp_path):
    units_dir = tmp_path / "units"
    cli("sync", "--unit-dir", str(units_dir), "--no-systemctl")
    (units_dir / "mishe-wake-genome.path").write_text("# mishe-generated: observation runtime (edit nothing here; run `mishe sync`)\nx\n")
    assert cli("doctor", "--unit-dir", str(units_dir)) == 1
    sig = store.read(site, "doctor", now=__import__("time").time())
    assert sig.value == "RED"
    # The flap clears in minutes, so the reading itself must name the cause a woken subscriber
    # could otherwise only re-derive while the transient is still live.
    assert "mishe-wake-genome.path" in sig.reason
    assert "drift" in sig.reason


def test_retiring_a_watched_signal_regenerates_units_so_doctor_stays_green(site, tmp_path, monkeypatch):
    """The 19:32Z and 20:07Z retires left each subscriber's .path unit watching a deleted
    signal until someone ran `mishe sync` by hand; retire now does that itself."""
    units_dir = tmp_path / "units"
    assert cli("signal", "register", "ci", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/ci.json" in (units_dir / "mishe-wake-genome.path").read_text()
    _healthy_root_fs_probe(site, units_dir, monkeypatch)
    assert cli("signal", "retire", "ci", "--reason", "experiment closed",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/ci.json" not in (units_dir / "mishe-wake-genome.path").read_text()
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0


def test_view_unknown_role_says_how_a_role_comes_to_exist(site, capsys):
    """`view` is where operating.md sends a newcomer asking who subscribes to a signal; a bare
    "unknown role" reads like a typo and hides that the answer is a charter plus a sync."""
    assert cli("view", "gardener") == 2
    err = capsys.readouterr().err
    assert "unknown role" in err
    assert str(site / "charters" / "gardener.md") in err and "mishe sync" in err


def test_registering_a_watched_signal_regenerates_units_so_doctor_stays_green(site, tmp_path, monkeypatch):
    """2027-01-01 11:22Z: registering a signal with --subscribers changed the registry but not
    the subscriber's generated path unit, so doctor flagged drift every run until a manual sync."""
    units_dir = tmp_path / "units"
    assert cli("signal", "register", "subq", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/subq.json" in (units_dir / "mishe-wake-genome.path").read_text()
    _healthy_root_fs_probe(site, units_dir, monkeypatch)
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    # Re-registering the same subscriber set does not rewrite units (no drift, no churn).
    assert cli("signal", "register", "subq", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/subq.json" in (units_dir / "mishe-wake-genome.path").read_text()
    # Changing subscribers drops the old watch line and adds the new one.
    assert cli("signal", "register", "subq", "--max-age", "60", "--subscribers", "docs",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/subq.json" not in (units_dir / "mishe-wake-genome.path").read_text()
    assert "signals/subq.json" in (units_dir / "mishe-wake-docs.path").read_text()
    # Dropping every subscriber removes the watch line too.
    assert cli("signal", "register", "subq", "--max-age", "60",
               "--unit-dir", str(units_dir), "--no-systemctl") == 0
    assert "signals/subq.json" not in (units_dir / "mishe-wake-docs.path").read_text()
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0


def test_register_warns_that_a_charterless_subscriber_gets_no_wake(site, tmp_path, capsys):
    """The registration succeeds, but nothing listens until the charter exists: the wake .path
    unit is generated from the charters, so silence here is a subscription that never fires."""
    units_dir = tmp_path / "units"
    flags = ("--unit-dir", str(units_dir), "--no-systemctl")
    assert cli("signal", "register", "weeds", "--max-age", "900", "--subscribers", "gardener", *flags) == 0
    err = capsys.readouterr().err
    assert "gardener has no charter" in err and "mishe sync" in err
    assert store.registry(site)["weeds"]["subscribers"] == ["gardener"]
    capsys.readouterr()
    assert cli("signal", "register", "weeds2", "--max-age", "900", "--subscribers", "genome", *flags) == 0
    assert "has no charter" not in capsys.readouterr().err


def test_register_warns_but_exits_zero_when_regeneration_refused_for_unbound_scratch_home(site, tmp_path, monkeypatch, capsys):
    """DM: novice round 129, T05 in sandbox clone. Register wrote the registration, but
    regenerating units against the default (live) unit dir was refused because the sandbox home
    is not bound there (plant_lock exit 2). The registration is correct; the sandbox cannot act
    on the refusal. Warn and exit 0 for an unbound/foreign-site refusal; keep real sync failures
    non-zero."""
    live_units = tmp_path / ".config" / "systemd" / "user"
    live_units.mkdir(parents=True)
    # live dir has no registry and no units for this prefix -> unbound refusal
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    # no --unit-dir/--no-systemctl: the book/novice command shape
    assert cli("signal", "register", "gardener-weeds", "--max-age", "900", "--subscribers", "genome") == 0
    out, err = capsys.readouterr()
    assert "regenerating units" in out
    assert "not regenerated" in err
    assert "--unit-dir" in err and "--no-systemctl" in err
    # registration itself stands
    assert store.registry(site)["gardener-weeds"]["subscribers"] == ["genome"]


def test_register_exits_zero_when_regeneration_refused_for_foreign_site(site, tmp_path, monkeypatch, capsys):
    """Foreign-site plant-lock refusal (prefix owned by another home) is also not actionable
    from a scratch/sandbox registration; warn and exit 0, keep registration."""
    live_units = tmp_path / ".config" / "systemd" / "user"
    live_units.mkdir(parents=True)
    other = tmp_path / "other-site"
    other.mkdir()
    (live_units / "mishe-plants.json").write_text(
        json.dumps({"plants": {"mishe": {"home": str(other)}}}))
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    assert cli("signal", "register", "gardener-weeds", "--max-age", "900", "--subscribers", "genome") == 0
    _out, err = capsys.readouterr()
    assert "not regenerated" in err
    assert store.registry(site)["gardener-weeds"]["subscribers"] == ["genome"]


def test_register_keeps_nonzero_when_regeneration_fails_for_real_sync_error(site, tmp_path, monkeypatch, capsys):
    """A real regeneration failure (not a plant-lock refusal) must still surface as non-zero."""
    monkeypatch.setattr(runtime_cli, "_regenerate_units", lambda *a, **k: 1)
    units_dir = tmp_path / "units"
    assert cli("signal", "register", "bad", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(units_dir), "--no-systemctl") == 1
    err = capsys.readouterr().err
    assert "not regenerated" in err
    # registration still stands (it was written before regeneration)
    assert store.registry(site)["bad"]["subscribers"] == ["genome"]

def test_doctor_no_observe_reports_without_publishing_the_meta_signal(site, tmp_path, capsys):
    """Publishing the meta-signal is what wakes the health subscriber, so a diagnostic run must be
    able to check doctor without flapping it — while still reporting the fault to its own caller."""
    units_dir = tmp_path / "units"
    cli("sync", "--unit-dir", str(units_dir), "--no-systemctl")
    (units_dir / "mishe-wake-genome.path").write_text(
        "# mishe-generated: observation runtime (edit nothing here; run `mishe sync`)\nx\n")
    before = store.rev(site, "doctor")
    assert cli("doctor", "--unit-dir", str(units_dir), "--no-observe") == 1
    assert store.rev(site, "doctor") == before            # nothing published
    assert not (site / "signals" / "doctor.json").exists()
    assert "drift" in capsys.readouterr().out             # the fault is still reported
    assert cli("doctor", "--unit-dir", str(units_dir)) == 1   # the scheduled monitor still publishes
    assert store.rev(site, "doctor") == before + 1


def test_a_doctors_run_inside_a_wake_never_publishes(site, tmp_path, monkeypatch, capsys):
    """Only the scheduled monitor is the liveness probe. A wake's own doctor -- a reproduction, a
    post-cleanup recheck -- must report but not publish, or the diagnostic flaps the signal and
    wakes health a second time (the 2026-11-15 22:06Z/22:08Z pair health itself published)."""
    units_dir = tmp_path / "units"
    cli("sync", "--unit-dir", str(units_dir), "--no-systemctl")
    (units_dir / "mishe-wake-genome.path").write_text(
        "# mishe-generated: observation runtime (edit nothing here; run `mishe sync`)\nx\n")
    before = store.rev(site, "doctor")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-health-example")
    assert cli("doctor", "--unit-dir", str(units_dir)) == 1   # reports the drift to the caller
    assert store.rev(site, "doctor") == before                # but publishes nothing
    assert not (site / "signals" / "doctor.json").exists()
    assert "drift" in capsys.readouterr().out
    monkeypatch.delenv("MISHE_WAKE_KEY")
    assert cli("doctor", "--unit-dir", str(units_dir)) == 1   # the monitor, outside any wake, publishes
    assert store.rev(site, "doctor") == before + 1


def test_a_silent_doctor_reads_unknown(site, tmp_path):
    cli("sync", "--unit-dir", str(tmp_path / "u"), "--no-systemctl")
    cli("doctor", "--unit-dir", str(tmp_path / "u"))
    later = __import__("time").time() + 3600
    assert store.read(site, "doctor", now=later).state == "UNKNOWN"


def test_doctor_reason_is_empty_when_green_and_bounded_when_red():
    from mishe_tauftauf.units import DoctorReport
    assert runtime_cli.doctor_reason(DoctorReport("GREEN")) == ""
    assert runtime_cli.doctor_reason(DoctorReport("RED", [])) == ""      # no cause to name
    report = DoctorReport("RED", [f"unit-{i}: drift from generated content" for i in range(50)])
    text = runtime_cli.doctor_reason(report)
    assert text.startswith("unit-0: drift")
    assert len(text) == runtime_cli.DOCTOR_REASON_LIMIT + 1               # truncated, not dropped
    assert text.endswith("…")


def test_failed_command_reports_to_resolver(site, monkeypatch):
    sent = []
    from mishe_tauftauf import failure, work_boundary
    monkeypatch.setattr(failure, "default_notify", lambda home, role, text: sent.append(role))
    monkeypatch.setattr(work_boundary, "unit_load_state", lambda unit: "loaded")  # host-independent: no real unit needed
    assert cli("failed", "mishe-wake@docs.service") == 0
    assert sent == ["health"]


def test_failed_command_exits_three_when_the_publication_lock_is_held(site, monkeypatch, capsys):
    # A held publication lock used to hang the reporter until its unit SIGTERMed it at 60 s.
    import fcntl
    from mishe_tauftauf import failure, work_boundary
    monkeypatch.setattr(failure, "PUBLICATION_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(work_boundary, "unit_load_state", lambda unit: "loaded")
    holder = (site / ".publication.lock").open("a+")
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        assert cli("failed", "mishe-wake@docs.service") == 3
    finally:
        holder.close()
    err = capsys.readouterr().err
    assert "failure recorded, resolver message not published" in err
    assert "held after 0.3s" in err
    # The failure itself is still recorded: only the resolver's message was lost.
    assert (site / "signals" / "failed-mishe-wake-docs-service.json").exists()


def test_signal_run_resolves_a_relative_script_against_the_callers_cwd(site, tmp_path, monkeypatch):
    # DM 311852: the producer runs in SITE_HOME, so ./check.sh typed in the caller's directory must
    # still be found there; the verdict then comes from the script, not from EngineNotStarted.
    cli("signal", "register", "weeds", "--max-age", "900")
    script = tmp_path / "weeds-check.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    assert cli("signal", "run", "weeds", "--timeout", "10", "--", "./weeds-check.sh") == 0
    assert store.read(site, "weeds", now=__import__("time").time()).value == "GREEN"


def test_signal_run_and_produce_commands(site):
    cli("signal", "register", "egress", "--max-age", "900")
    assert cli("signal", "run", "egress", "--timeout", "10", "--", sys.executable, "-c", "pass") == 0
    now = __import__("time").time()
    assert store.read(site, "egress", now=now).value == "GREEN"
    assert cli("signal", "run", "egress", "--timeout", "10", "--", "/nonexistent/x") == 2
    cli("signal", "register", "dispatch", "--max-age", "900")
    assert cli("produce", "dispatch") == 0
    assert store.read(site, "dispatch", now=now).value == "GREEN"


def test_recording_an_unknown_signal_arms_the_next_due_timer(site, monkeypatch):
    # Every command that writes signal state re-arms the timer to the next real due thing: observe,
    # signal run and produce all do. Recording an UNKNOWN used to skip it, so the timer kept firing on
    # the target computed before the reading changed (the finding that refused moving-pin-5c0a3e5c).
    from mishe_tauftauf import arm as armmod
    cli("signal", "register", "ci", "--max-age", "900")
    armed = []
    monkeypatch.setattr(armmod, "arm", lambda home, *, scheduler: armed.append(home))
    assert cli("signal", "observe-unknown", "ci", "--reason", "no readable observation", "--source", "t") == 0
    assert armed == [site]
    now = __import__("time").time()
    signal = store.read(site, "ci", now=now)
    assert signal.state == "UNKNOWN"
    assert signal.reason == "no readable observation"


def test_sync_installs_declared_producers_and_doctor_agrees(site, tmp_path, monkeypatch):
    (site / "producers.json").write_text(
        '[{"name":"egress","command":["/bin/true"],"every":300,"signal":{"max_age":900,"subscribers":["genome"]}}]')
    d = tmp_path / "u"
    assert cli("sync", "--unit-dir", str(d), "--no-systemctl") == 0
    assert (d / "mishe-producer-egress.timer").exists()
    assert "signal run egress" in (d / "mishe-producer-egress.service").read_text()
    # A render into a scratch unit dir claims nothing, so the wake watch list names no signal it
    # did not register: an unclaimed watch would have no producer behind it.
    assert "signals/egress.json" not in (d / "mishe-wake-genome.path").read_text()
    _healthy_root_fs_probe(site, d, monkeypatch)
    assert cli("doctor", "--unit-dir", str(d)) == 0


def test_a_scratch_unit_dir_render_does_not_register_duties_it_does_not_install(site, tmp_path, monkeypatch):
    """A probe render writes units systemd never loads. Registering their signals anyway leaves a
    watch with no producer: it expires to UNKNOWN on max_age and wakes the resolver with no unit
    to look at (2026-11-17: main-publication registered 23:30:53 by a render into /tmp/probe, no
    mishe-producer-main-publication unit installed, signal UNKNOWN at 23:50)."""
    probe = tmp_path / "probe"
    assert cli("sync", "--unit-dir", str(probe), "--no-systemctl", "--repo", str(REPO_ROOT),
               "--pythonpath", str(REPO_ROOT / "src")) == 0
    assert (probe / "mishe-producer-ci.timer").exists()
    assert "ci" not in store.registry(site)               # rendered, not claimed

    monkeypatch.setenv("HOME", str(tmp_path))             # now the same render is the live install
    live = tmp_path / ".config" / "systemd" / "user"
    # A fresh live directory has no binding for the prefix (CI), so the first live sync claims it
    # explicitly; the plant lock refuses an unbound prefix otherwise.
    assert cli("sync", "--unit-dir", str(live), "--no-systemctl", "--repo", str(REPO_ROOT),
               "--pythonpath", str(REPO_ROOT / "src"), "--claim-prefix") == 0
    assert (live / "mishe-producer-ci.timer").exists()
    assert store.registry(site)["ci"]["subscribers"] == ["genome"]
    assert "signals/ci.json" in (live / "mishe-wake-genome.path").read_text()   # claimed, so watched

    assert cli("sync", "--unit-dir", str(live), "--uninstall", "--no-systemctl") == 0
    assert "ci" in store.registry(site)                   # uninstall removes units, not the registration


def test_releasing_the_hold_offers_the_owed_role(site, monkeypatch):
    from mishe_tauftauf import wake
    started = []
    monkeypatch.setattr(wake, "systemd_starter", started.append)
    owed.touch_inbox(site, "genome")
    cli("hold", "on", "--reason", "test hold")
    cli("hold", "off")
    assert started == ["genome"]


def test_releasing_the_hold_starts_every_owed_role_without_a_new_trigger(site, monkeypatch):
    from mishe_tauftauf import wake
    started = []
    monkeypatch.setattr(wake, "systemd_starter", started.append)
    owed.touch_inbox(site, "genome")
    owed.touch_inbox(site, "health")
    cli("hold", "on", "--reason", "test hold")
    assert started == []                       # held: nothing fires yet
    cli("hold", "off")
    assert sorted(started) == ["genome", "health"]


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_sync_installs_every_duty_and_routes_failures_to_its_resolver(site, tmp_path):
    d = tmp_path / "u"
    # Render the units from the tree under test.  Without --pythonpath the sync takes its duties from the
    # *deployed pin* (``default_pythonpath`` reads the installed wake unit), so a working-tree run rendered
    # the units from the pinned release's duties.json and this assertion described the pin, not this tree:
    # it passed on 8a2dc8fc's CI (no ambient pin) and failed the same commit's own delivery check.
    assert cli("sync", "--unit-dir", str(d), "--no-systemctl", "--repo", str(REPO_ROOT),
               "--pythonpath", str(REPO_ROOT / "src")) == 0
    for duty in ("ci", "dispatch", "egress-mesh-home", "egress-note3", "egress-imac-rozalia", "devto", "budget", "host-capacity"):
        assert (d / f"mishe-producer-{duty}.timer").exists(), duty
    devto_unit = (d / "mishe-producer-devto.service").read_text()
    assert "--red-codes 2" in devto_unit and "--unknown-codes 3" in devto_unit
    from mishe_tauftauf import failure
    assert failure.resolver_for(site, "mishe-producer-egress-mesh-home.service") == "health"
    assert failure.resolver_for(site, "mishe-producer-ci.service") == "genome"
    # Review of 20f172c7: a failed health debounce must not route to health's own inbox (self-retrigger).
    assert failure.resolver_for(site, "mishe-wake-debounce-health.service") == "genome"
    assert failure.resolver_for(site, "mishe-wake@health.service") == "genome"


def test_doctor_is_red_when_a_duty_resolver_has_no_charter(site, tmp_path, monkeypatch):
    d = tmp_path / "u"
    cli("sync", "--unit-dir", str(d), "--no-systemctl", "--repo", str(REPO_ROOT))
    _healthy_root_fs_probe(site, d, monkeypatch)
    assert cli("doctor", "--unit-dir", str(d), "--repo", str(REPO_ROOT)) == 0
    (site / "charters" / "health.md").unlink()
    cli("sync", "--unit-dir", str(d), "--no-systemctl", "--repo", str(REPO_ROOT))
    assert cli("doctor", "--unit-dir", str(d), "--repo", str(REPO_ROOT)) == 1


def test_migrate_command_reports_and_is_repeatable(site, capsys):
    assert cli("migrate") == 0
    out = capsys.readouterr().out
    assert "open_dispatches" in out
    assert (site / "intentions" / "genome" / "migrate-wall-next-actions.json").exists()
    assert cli("migrate") == 0


def test_init_installs_default_charters_and_operator_can_send_a_dm(tmp_path, capsys):
    import subprocess
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    home = tmp_path / ".mishe-tauftauf"
    assert _cli.main(["--home", str(home), "init"]) == 0
    assert (home / "charters" / "genome.md").exists() and (home / "charters" / "health.md").exists()
    assert _cli.main(["--home", str(home), "wall", "dm", "--source", "operator", "--to", "genome", "--text", "hi"]) == 0
    assert (home / "inbox" / "genome").exists()


def test_constants_borrowed_from_heavy_modules_stay_equal():
    from mishe_tauftauf import wake, yielding
    assert runtime_cli.WAKE_TIMEOUT == wake.DEFAULT_TIMEOUT
    assert runtime_cli.YIELD_RESULTS == yielding.RESULTS


def test_every_runtime_command_is_in_the_one_parser():
    from mishe_tauftauf import cli
    commands = set(cli.parser()._subparsers._group_actions[0].choices)
    assert {"wake", "yield", "signal", "inbox", "hold", "arm", "due", "failed", "sync", "doctor", "produce", "migrate"} <= commands


def test_discover_show_marks_unanchored_retained_readings_unknown(site, monkeypatch, capsys):
    from mishe_tauftauf import discovery
    monkeypatch.setattr(discovery, "latest", lambda h: {"created":"old", "node":"host", "observations":[{"id":"sense.disk.free","state":"verified","sample":42}]})
    assert cli("discover", "show") == 0
    text = capsys.readouterr().out
    assert "acquisition=unknown" in text
    assert "UNKNOWN retained=verified" in text


def test_discover_show_keeps_fresh_per_source_unknowns(site, monkeypatch, capsys):
    from mishe_tauftauf import discovery, scan_freshness
    point = scan_freshness.endpoint()
    monkeypatch.setattr(discovery, "latest", lambda h: {"created":"now", "node":"host", "acquisition":{"start":point,"end":scan_freshness.endpoint()},"observations":[{"id":"sense.body.redmi10","state":"unknown","sample":"consumer-poll-stale"}]})
    assert cli("discover", "show") == 0
    text = capsys.readouterr().out
    assert "acquisition=recent" in text and "unknown sample=consumer-poll-stale" in text


def test_discover_show_marks_stale_readings_unknown(site, monkeypatch, capsys):
    from mishe_tauftauf import discovery, scan_freshness
    monkeypatch.setattr(discovery, "latest", lambda h: {"created":"old", "node":"host", "observations":[{"id":"sense.disk.free","state":"verified","sample":42}]})
    monkeypatch.setattr(scan_freshness, "age_bounds", lambda snapshot: (901_000_000_000,902_000_000_000))
    assert cli("discover", "show") == 0
    text = capsys.readouterr().out
    assert "acquisition=stale" in text and "UNKNOWN retained=verified" in text


def test_discover_show_expires_readings_by_their_own_deadline(site, monkeypatch, capsys):
    # Note3 light carries a 30 s validity inside a ~10 min scan cadence: the
    # stored verified state was true at scan time but expired before a later
    # reader runs `discover show`.
    from mishe_tauftauf import discovery, scan_freshness
    point = scan_freshness.endpoint()
    now = time.time()
    monkeypatch.setattr(discovery, "latest", lambda h: {
        "created": "now", "node": "host",
        "acquisition": {"start": point, "end": scan_freshness.endpoint()},
        "observations": [
            {"id": "sense.space.light", "state": "verified", "sample": "note3 0lux",
             "expires_epoch_s": now - 1},
            {"id": "sense.space.light.adb-sampler", "state": "verified", "sample": "adb 0lux",
             "expires_epoch_s": now + 600},
        ]})
    assert cli("discover", "show") == 0
    text = capsys.readouterr().out
    assert ("sense.space.light UNKNOWN expired (verified when scanned, validity ended since) "
            "sample=note3 0lux") in text
    assert "sense.space.light.adb-sampler verified sample=adb 0lux" in text


def test_default_pythonpath_is_the_installed_wake_pin(tmp_path, monkeypatch):
    units_dir = tmp_path / ".config" / "systemd" / "user"
    units_dir.mkdir(parents=True)
    (units_dir / "mishe-wake@.service").write_text(
        "[Service]\nEnvironment=PYTHONPATH=/x/releases/abc/src\n", encoding="utf-8")
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    assert runtime_cli.default_pythonpath() == "/x/releases/abc/src"


def test_default_pythonpath_falls_back_to_checkout_without_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    assert runtime_cli.default_pythonpath() == str(Path(runtime_cli.__file__).resolve().parents[1])


def _doctor_feed_calls(site, tmp_path, monkeypatch):
    """Run doctor on a site with a tape and record each Feed.entries(verify_records=...) call."""
    from mishe_tauftauf import feed as feed_mod
    units_dir = tmp_path / "units"
    assert cli("sync", "--unit-dir", str(units_dir), "--no-systemctl") == 0
    _healthy_root_fs_probe(site, units_dir, monkeypatch)
    (site / "chat.log").write_bytes(b"")
    seen = []
    real = feed_mod.Feed.entries

    def spy(self, *a, **kw):
        seen.append(kw.get("verify_records", True))
        return real(self, *a, **kw)
    monkeypatch.setattr(feed_mod.Feed, "entries", spy)
    return units_dir, seen


def _fake_tape(monkeypatch, seen, length, scan=None):
    """Stand in for the tape: the whole-tape scan records "parse", a window records its start.

    ``length`` is the current entry count (an int or a callable), and ``scan`` may
    replace the scan's own side effect. The real framer is not needed to test the
    cursor, so these tests run without a built mishe-tape.
    """
    from types import SimpleNamespace
    from mishe_tauftauf import feed as feed_mod

    def current():
        return length() if callable(length) else length

    def fake_scan(self):
        seen.append("parse")
        return scan() if scan is not None else current()

    def fake_entries(self, *a, **kw):
        start = kw.get("start", 1)
        seen.append(start)
        return [SimpleNamespace(sequence=s) for s in range(start, min(start + kw["limit"], current() + 1))]
    monkeypatch.setattr(feed_mod.Feed, "scan", fake_scan)
    monkeypatch.setattr(feed_mod.Feed, "entries", fake_entries)


def test_doctor_verifies_one_window_per_run_and_advances_cursor(site, tmp_path, monkeypatch):
    """Doctor verifies a FEED_VERIFY_SLICE window per run, advances the stamped cursor,
    and wraps at the tape end, completing a cycle with the stamp time."""
    import time
    from mishe_tauftauf import runtime_cli as rc
    units_dir, seen = _doctor_feed_calls(site, tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "FEED_VERIFY_SLICE", 2)
    _fake_tape(monkeypatch, seen, length=5)
    stamp = site / "doctor-feed-verified.json"
    for expected_cursor in (3, 5):
        assert cli("doctor", "--unit-dir", str(units_dir)) == 0
        assert json.loads(stamp.read_text())["cursor"] == expected_cursor
    assert seen == ["parse", 1, "parse", 3]
    assert json.loads(stamp.read_text())["verified_at"] == 0.0   # no cycle completed yet
    seen.clear()
    before = time.time()
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0     # window [5] is short: wrap
    assert seen == ["parse", 5]
    written = json.loads(stamp.read_text())
    assert written["cursor"] == 1 and written["verified_at"] >= before
    seen.clear()
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    assert seen == ["parse", 1]                                  # the next cycle starts at the head


def test_doctor_first_run_verifies_from_head(site, tmp_path, monkeypatch):
    units_dir, seen = _doctor_feed_calls(site, tmp_path, monkeypatch)
    _fake_tape(monkeypatch, seen, length=0)
    assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    assert seen == ["parse", 1]                                  # tape parse, then one window from the head
    stamp = json.loads((site / "doctor-feed-verified.json").read_text())
    assert stamp["cursor"] == 1                                  # empty tape: the window wrapped at once


def test_doctor_reads_malformed_stamp_json_as_head(site, tmp_path, monkeypatch):
    """A stamp that is not a valid cursor object restarts the cycle at the head, not a doctor crash."""
    units_dir, seen = _doctor_feed_calls(site, tmp_path, monkeypatch)
    _fake_tape(monkeypatch, seen, length=0)
    stamp = site / "doctor-feed-verified.json"
    for garbage in ('["just", "a", "list"]', '"unix epoch string"', '42', '{"cursor": "x"}'):
        stamp.write_text(garbage)
        seen.clear()
        assert cli("doctor", "--unit-dir", str(units_dir)) == 0
        assert seen == ["parse", 1]
    assert '"cursor"' in stamp.read_text()                       # a valid object is written back


def test_doctor_stays_red_on_corrupt_tape_without_full_pass(site, tmp_path, monkeypatch):
    from mishe_tauftauf import feed as feed_mod
    units_dir, seen = _doctor_feed_calls(site, tmp_path, monkeypatch)
    def boom(self):
        raise feed_mod.FeedError("bad line")
    monkeypatch.setattr(feed_mod.Feed, "scan", boom)
    assert cli("doctor", "--unit-dir", str(units_dir)) == 1
    assert store.read(site, "doctor", now=__import__("time").time()).value == "RED"


def test_doctor_feed_cycle_retains_coverage_while_tape_grows(site, tmp_path, monkeypatch):
    """Every sequence is verified at least once per cycle even as the tape grows:
    an entry appended after a completed cycle is still covered by the next one,
    never starved by the cursor restarting at the head."""
    from types import SimpleNamespace
    from mishe_tauftauf import feed as feed_mod, runtime_cli as rc
    units_dir, _ = _doctor_feed_calls(site, tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "FEED_VERIFY_SLICE", 2)
    tape = {"length": 3}
    verified = set()

    def window(self, *a, **kw):
        start = kw.get("start", 1)
        end = min(start + kw["limit"] - 1, tape["length"])
        verified.update(range(start, end + 1))
        return [SimpleNamespace(sequence=s) for s in range(start, end + 1)]

    _fake_tape(monkeypatch, [], length=lambda: tape["length"])
    monkeypatch.setattr(feed_mod.Feed, "entries", window)
    for _ in range(2):                                       # ceil(3/2) runs cover [1..3]
        assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    assert verified == {1, 2, 3}
    tape["length"] = 5                                       # two entries appended after the cycle
    verified.clear()
    for _ in range(3):                                       # ceil(5/2) runs cover [1..5]
        assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    assert verified == {1, 2, 3, 4, 5}


def test_doctor_reports_a_stalled_feed_cycle_so_lost_coverage_is_visible(site, tmp_path, monkeypatch):
    """A cycle that never reaches the tape end turns doctor RED and the doctor signal RED.
    The tape grows by one slice between runs, so the cursor advances but never wraps and
    verified_at never advances; the run budget is the tape length the cycle began with,
    frozen, so that growth cannot inflate the expected count and hide the stall."""
    from types import SimpleNamespace
    from mishe_tauftauf import feed as feed_mod, runtime_cli as rc
    units_dir, _ = _doctor_feed_calls(site, tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "FEED_VERIFY_SLICE", 2)
    monkeypatch.setattr(rc, "FEED_VERIFY_STALL_FACTOR", 2)
    tape = {"length": 4}

    def scan():
        tape["length"] += 2                                   # the tape outgrows one slice per run
        return tape["length"]

    def window(self, *a, **kw):
        start = kw.get("start", 1)
        end = min(start + kw["limit"] - 1, tape["length"])
        return [SimpleNamespace(sequence=s) for s in range(start, end + 1)]

    _fake_tape(monkeypatch, [], length=4, scan=scan)
    monkeypatch.setattr(feed_mod.Feed, "entries", window)
    states = []
    for _ in range(8):                                        # enough runs to cross the budget
        cli("doctor", "--unit-dir", str(units_dir))
        states.append(store.read(site, "doctor", now=__import__("time").time()).value)
    assert "RED" in states, states
    stamp = json.loads((site / "doctor-feed-verified.json").read_text())
    assert stamp["cursor"] > 1 and stamp["verified_at"] == 0.0   # advanced, never wrapped
    assert stamp["cycle_runs"] > 0


def test_doctor_completes_a_cycle_under_slow_tape_growth_without_a_stall(site, tmp_path, monkeypatch):
    """A tape that grows slower than one slice per run still wraps within its budget, so the
    stall detector stays quiet and an entry appended mid-cycle is still covered."""
    from types import SimpleNamespace
    from mishe_tauftauf import feed as feed_mod, runtime_cli as rc
    units_dir, _ = _doctor_feed_calls(site, tmp_path, monkeypatch)
    monkeypatch.setattr(rc, "FEED_VERIFY_SLICE", 2)
    monkeypatch.setattr(rc, "FEED_VERIFY_STALL_FACTOR", 2)
    tape = {"length": 4, "runs": 0}

    def scan():
        tape["runs"] += 1
        if tape["runs"] == 2:                                 # one entry appended mid-cycle
            tape["length"] += 1
        return tape["length"]

    def window(self, *a, **kw):
        start = kw.get("start", 1)
        end = min(start + kw["limit"] - 1, tape["length"])
        return [SimpleNamespace(sequence=s) for s in range(start, end + 1)]

    _fake_tape(monkeypatch, [], length=lambda: tape["length"], scan=scan)
    monkeypatch.setattr(feed_mod.Feed, "entries", window)
    for _ in range(5):
        assert cli("doctor", "--unit-dir", str(units_dir)) == 0
    assert json.loads((site / "doctor-feed-verified.json").read_text())["verified_at"] > 0


@pytest.mark.parametrize("text", ["$(cat /tmp/wall.md)\n", "`cat wall.md`", "  $(< /tmp/wall.md)  "])
def test_yield_refuses_a_wall_that_is_only_an_unexpanded_command(site, monkeypatch, capsys, tmp_path, text):
    """A quoted heredoc saved the literal '$(cat /tmp/wall.md)' as a mind's wall (pub, 2026-11-27, 4 wakes)."""
    monkeypatch.setenv("MISHE_ROLE", "genome")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-genome-1")
    monkeypatch.setattr("mishe_tauftauf.yielding.settle", lambda *a, **k: pytest.fail("the wall was saved"))
    body = tmp_path / "wall.md"
    body.write_text(text)
    assert cli("yield", "--result", "verified", "--file", str(body)) == 2
    assert "unexpanded shell command" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["# wall\nran $(cat x) today", "$(date) was the stamp\nsecond line)", "Work"])
def test_yield_accepts_prose_that_merely_mentions_commands(site, monkeypatch, tmp_path, text):
    monkeypatch.setenv("MISHE_ROLE", "genome")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-genome-1")
    saved = []
    monkeypatch.setattr("mishe_tauftauf.yielding.settle", lambda *a, **k: saved.append(k["text"]) or "ok")
    monkeypatch.setattr("mishe_tauftauf.arm.arm", lambda *a, **k: "")
    body = tmp_path / "wall.md"
    body.write_text(text)
    assert cli("yield", "--result", "verified", "--file", str(body)) == 0
    assert saved == [text]

def test_yield_prints_its_receipt_before_arming_and_reports_a_failed_rearm(site, monkeypatch, capsys, tmp_path):
    """Under host load the arm outlasted the harness window and settled wakes were lost as
    'no yield: ended on a backgrounded command' (2026-12-15, 11 losses in 24 h). The receipt
    line must reach stdout before the arm runs; a failed re-arm is reported, not swallowed."""
    monkeypatch.setenv("MISHE_ROLE", "genome")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-genome-1")
    monkeypatch.setattr("mishe_tauftauf.yielding.settle", lambda *a, **k: "ok settled")
    seen_out = []
    def failing_arm(*a, **k):
        seen_out.append(capsys.readouterr().out)
        raise RuntimeError("manager unreachable")
    monkeypatch.setattr("mishe_tauftauf.arm.arm", failing_arm)
    body = tmp_path / "wall.md"
    body.write_text("done\n")
    assert cli("yield", "--result", "verified", "--file", str(body)) == 1
    err = capsys.readouterr().err
    assert seen_out == ["ok settled\n"]
    assert "re-arm failed" in err and "manager unreachable" in err


def test_default_pythonpath_ignores_live_pin_for_another_home(tmp_path, monkeypatch):
    units_dir = tmp_path / ".config" / "systemd" / "user"
    units_dir.mkdir(parents=True)
    live = tmp_path / "live"
    (units_dir / "mishe-wake@.service").write_text(
        f"[Service]\nEnvironment=PYTHONPATH=/x/releases/abc/src\nEnvironment=MISHE_SEED_HOME={live}\n",
        encoding="utf-8")
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    monkeypatch.setenv("MISHE_SEED_HOME", str(sandbox))
    assert runtime_cli.default_pythonpath() == str(Path(runtime_cli.__file__).resolve().parents[1])
    monkeypatch.setenv("MISHE_SEED_HOME", str(live))
    assert runtime_cli.default_pythonpath() == "/x/releases/abc/src"

def test_default_pythonpath_reads_the_wake_unit_for_the_wanted_home(tmp_path, monkeypatch):
    """Plants share one user manager: tgft's pin lives in tgft-wake@, not mishe-wake@.

    The main-only lookup made tgft promotion refuse with 'previous SHA does not
    match installed wake consumer pin' (deliver-run-182439, 2026-12-12).
    """
    units_dir = tmp_path / ".config" / "systemd" / "user"
    units_dir.mkdir(parents=True)
    main_home = tmp_path / "main-site"
    tgft_home = tmp_path / "tgft-site"
    (units_dir / "mishe-wake@.service").write_text(
        f"[Service]\nEnvironment=PYTHONPATH={main_home}/runtime/current/src\nEnvironment=MISHE_SEED_HOME={main_home}\n",
        encoding="utf-8")
    (units_dir / "tgft-wake@.service").write_text(
        f"[Service]\nEnvironment=PYTHONPATH={tgft_home}/runtime/current/src\nEnvironment=MISHE_SEED_HOME={tgft_home}\n",
        encoding="utf-8")
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("MISHE_SEED_HOME", str(tgft_home))
    assert runtime_cli.default_pythonpath() == f"{tgft_home}/runtime/current/src"
    monkeypatch.setenv("MISHE_SEED_HOME", str(main_home))
    assert runtime_cli.default_pythonpath() == f"{main_home}/runtime/current/src"

def test_retire_reports_refused_regeneration_and_exits_nonzero(site, tmp_path, monkeypatch, capsys):
    """DM 312871: in a sandbox, retire printed "retired NAME" then "refused: prefix mishe
    belongs to the live site, not the sandbox" yet exited 0, so a newcomer could not tell
    whether regeneration happened. The retire itself stands, but the refused regeneration
    must exit non-zero, say what stands, and name the sandbox-safe invocation."""
    live_units = tmp_path / ".config" / "systemd" / "user"
    live_units.mkdir(parents=True)
    other = tmp_path / "other-site"
    other.mkdir()
    (live_units / "mishe-plants.json").write_text(
        json.dumps({"plants": {"mishe": {"home": str(other)}}}))
    monkeypatch.setattr(runtime_cli.Path, "home", classmethod(lambda cls: tmp_path))
    # Register into a scratch unit dir so the setup does not itself hit the fake live one.
    assert cli("signal", "register", "ci", "--max-age", "60", "--subscribers", "genome",
               "--unit-dir", str(tmp_path / "scratch-units"), "--no-systemctl") == 0
    capsys.readouterr()
    # No --unit-dir/--no-systemctl: the book command. The default unit dir is the fake live
    # one, whose registry binds prefix mishe to another site, so regeneration is refused.
    assert cli("signal", "retire", "ci", "--reason", "experiment closed") == 2
    out, err = capsys.readouterr()
    assert "retired ci" in out
    assert "regenerating units" in out
    assert "not regenerated" in err
    assert "--unit-dir" in err and "--no-systemctl" in err
    assert "ci" not in store.registry(site)  # the retire itself stands; only regeneration failed

def test_signal_run_help_names_the_command_after_dashes(capsys):
    """DM 313091: `mishe signal run --help` showed only `name`; the command after `--`
    is stripped by command_tail before argparse, so the usage must spell it or a
    newcomer cannot run their own check once and see RED/GREEN."""
    with pytest.raises(SystemExit) as raised:
        _cli.parser().parse_args(["signal", "run", "--help"])
    assert raised.value.code == 0
    out = capsys.readouterr().out
    assert "-- CMD..." in out
    assert "after --" in out


def _release_fixture(site, monkeypatch):
    pin = "a" * 40
    release = site / "releases" / pin
    release.mkdir(parents=True)
    (site / "runtime").mkdir()
    (site / "runtime" / "current").symlink_to(release)
    from mishe_tauftauf import release_promotion
    monkeypatch.setattr(release_promotion, "advance_target",
                        lambda repo, pin, head=None: ("b" * 40, "newest ordinary commit"))
    return pin


def test_release_advance_from_a_wake_is_refused_before_promoting(site, monkeypatch, capsys):
    """A wake holds the shared dispatch lock the promotion drains; an in-wake advance waits
    on itself to the hard cap (2026-12-27 witness) and blocks the delivery cadence."""
    from mishe_tauftauf import release_promotion
    _release_fixture(site, monkeypatch)
    monkeypatch.setenv("MISHE_ROLE", "witness")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-witness-1")
    monkeypatch.setattr(release_promotion, "promote",
                        lambda *a, **k: pytest.fail("in-wake advance reached promote"))
    assert cli("release", "advance", "--repo", str(site),
               "--check-file", str(site / "check.json"),
               "--observe-file", str(site / "observe.json")) == 2
    err = capsys.readouterr().err
    assert "release advance cannot run inside a wake" in err
    assert "mishe release request" in err


def test_release_promote_from_a_wake_is_refused(site, monkeypatch, capsys):
    from mishe_tauftauf import release_promotion
    monkeypatch.setenv("MISHE_ROLE", "witness")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-witness-1")
    monkeypatch.setattr(release_promotion, "promote",
                        lambda *a, **k: pytest.fail("in-wake promote reached promote"))
    assert cli("release", "promote", "--sha", "b" * 40, "--previous", "a" * 40,
               "--repo", str(site), "--check-file", str(site / "check.json"),
               "--observe-file", str(site / "observe.json")) == 2
    assert "release promote cannot run inside a wake" in capsys.readouterr().err


def test_release_advance_plan_and_cadence_are_not_refused(site, monkeypatch, capsys):
    """--plan is read-only, and the ordinary delivery path has no wake identity."""
    from mishe_tauftauf import release_promotion
    _release_fixture(site, monkeypatch)
    monkeypatch.delenv("MISHE_ROLE", raising=False)
    monkeypatch.delenv("MISHE_WAKE_KEY", raising=False)
    monkeypatch.setattr(release_promotion, "promote",
                        lambda *a, **k: {"phase": "delivered"})
    check = site / "check.json"
    observe = site / "observe.json"
    check.write_text('["true"]')
    observe.write_text('["true"]')
    assert cli("release", "advance", "--repo", str(site),
               "--check-file", str(check), "--observe-file", str(observe)) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "delivered"
    monkeypatch.setenv("MISHE_ROLE", "witness")
    monkeypatch.setenv("MISHE_WAKE_KEY", "wake-witness-1")
    assert cli("release", "advance", "--plan", "--repo", str(site)) == 0
    assert json.loads(capsys.readouterr().out)["target"] == "b" * 40

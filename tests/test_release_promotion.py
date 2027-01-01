import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import pytest
from mishe_tauftauf import release_promotion as p
from mishe_tauftauf.state_files import read_json, write_json
from mishe_tauftauf import engine_router


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


_REAL_SUBPROCESS_RUN = subprocess.run


def _delegate_non_systemd(fake):
    """Let release-ledger reads reach the real binary while a test fakes systemd."""
    def run(argv, **kw):
        if argv and argv[0] in ("systemd-run", "systemctl"):
            return fake(argv, **kw)
        return _REAL_SUBPROCESS_RUN(argv, **kw)
    return run


@pytest.fixture
def tree(tmp_path):
    repo=tmp_path / "repo"; repo.mkdir(); home=tmp_path / "home"; home.mkdir()
    git(repo, "init", "-q"); git(repo, "config", "user.name", "test"); git(repo, "config", "user.email", "t@example.org")
    (repo / "docs").mkdir(); (repo / "docs/page.md").write_text("old")
    git(repo,"add",".");git(repo,"commit","-qm","old"); old=git(repo,"rev-parse","HEAD")
    (repo / "docs/page.md").write_text("new");git(repo,"add",".");git(repo,"commit","-qm","new")
    return repo,home,old,git(repo,"rev-parse","HEAD")


@pytest.fixture(autouse=True)
def _guard_latch_absent(tmp_path, monkeypatch):
    # Hermetic: a latch on the host running the suite must not change what promote() does here.
    monkeypatch.setattr(p, "CONTAINMENT_STATE", tmp_path / "no-containment")


def test_run_timeout_keeps_the_partial_output_ahead_of_the_timeout_line(tmp_path):
    # 2026-12-12: two dfb9f0be delivery checks hit the 1,500 s outer timeout and their records
    # kept only "timed out after 1500 seconds" — no pytest progress survived to name the stage.
    # TimeoutExpired carries the captured-so-far output as bytes; run() must decode and keep a
    # bounded tail, with the timeout line still last for failing_line and greps.
    script = ("import sys, time\n"
              "print('stage: pytest 40%', flush=True)\n"
              "print('err-line', file=sys.stderr, flush=True)\n"
              "time.sleep(30)\n")
    result = p.run([sys.executable, "-c", script], cwd=tmp_path, env=dict(os.environ), timeout=2)
    assert result["code"] is None
    assert result["timed_out"] is True
    assert result["timeout_s"] == 2
    assert "stage: pytest 40%" in result["output"]
    assert "err-line" in result["output"]
    assert result["output"].rstrip().endswith("timed out after 2 seconds")


def test_failed_probe_restores_old_consumer_and_records_events(tree):
    repo,home,old,sha=tree; pins=[old]; probes=[]
    def activate(source, target): pins[0]=target
    def probe(argv, **kw):
        probes.append(pins[0]); return dict(code=int(pins[0]==sha), output=pins[0])
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert 2+2==4"],observe=["probe"],
                previous=old,activate=activate,probe=probe,reviewer=lambda *a: None,closure=lambda *a: None)
    assert pins[0]==old
    assert probes==[sha,old]
    assert r["phase"]=="rolled-back"
    assert not r.get("delivery_verified",False)


def test_rollback_probe_imports_the_new_probe_not_the_old_release(tree):
    # 7f10caa4 rolled back and its rollback probe failed with 'No module named mishe_tauftauf.pin_observation':
    # the probe ran with PYTHONPATH naming the old release, which does not carry the probe module.
    repo,home,old,sha=tree; pins=[old]; envs=[]
    def activate(source, target): pins[0]=target
    def probe(argv, **kw):
        envs.append(kw["env"]["PYTHONPATH"]); return dict(code=int(pins[0]==sha), output=pins[0])
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
                previous=old,activate=activate,probe=probe,reviewer=lambda *a: None,closure=lambda *a: None)
    assert r["phase"]=="rolled-back"
    assert envs==[str(Path(r["source"])/"src"), str(Path(r["source"])/"src")]


def test_observe_drains_from_the_flip_activate_returns_not_a_post_sync_stamp(tree):
    """2026-11-19 6c0c9c7f: mishe-wake@steward started 7.6 s after the pin flipped, while the
    activation's unit sync still ran, so it already resolved the new pin; the cutoff stamped
    after that sync classified the invocation as old, and the bounded 420 s drain timed out
    on a wake that may legally run 35 minutes, rolling a healthy promotion back. The observer
    cutoff must be the flip instant activate() returns, never a later post-sync stamp."""
    repo,home,old,sha=tree; envs=[]
    flip_us=int(time.monotonic_ns() // 1000) - 8_000_000   # the flip, stamped 8 s before any post-sync read
    def activate(source, target): return flip_us
    def probe(argv, **kw):
        envs.append(kw["env"]["MISHE_PIN_CUTOFF_US"]); return dict(code=0, output="ok")
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
                previous=old,activate=activate,probe=probe,reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="delivered"
    assert envs==[str(flip_us)]


@pytest.mark.parametrize("wrong_queued_pin", [False, True])
def test_default_promotion_uses_the_rename_cutoff_before_the_pin_mirror(tree, monkeypatch, wrong_queued_pin):
    from mishe_tauftauf import consumer_fence, pin_observation, runtime_cli, signal_store

    repo, home, old, sha = tree
    old_source = p.materialize(home, repo, old)
    p.point(home, old_source)
    (home / "bin").mkdir()
    signal_store.register(home, "moving-pin-delivery", max_age=120, subscribers=["field-review"])
    monkeypatch.setattr(runtime_cli, "default_pythonpath", lambda: str(p.current_link(home) / "src"))
    monkeypatch.setattr(runtime_cli, "run_units", lambda *args: None)
    monkeypatch.setattr(p, "config_paths", lambda home: [])
    monkeypatch.setattr(p, "reload_units", lambda: None)
    monkeypatch.setattr(p.boundary, "invoke_arm_consumer", lambda *args: {"result": "success"})

    clock_us = 10_000_000
    starts = {}
    real_mirror = p._mirror_pin_record

    def mirror(home, source):
        nonlocal clock_us
        assert p.current_link(home).resolve() == source
        starts[source.name] = clock_us + 1_000_000
        clock_us += 2_000_000
        real_mirror(home, source)

    monkeypatch.setattr(p, "_mirror_pin_record", mirror)
    monkeypatch.setattr(p.time, "monotonic_ns", lambda: clock_us * 1000)
    monkeypatch.setattr(consumer_fence, "cgroup_pids", lambda group: [123] if group else [])

    def probe(argv, *, cwd, env, timeout):
        pin = pin_observation.check_pointer(home, cwd) / "src"
        rows = {
            "mishe-wake@fixture.service": {
                "ActiveState": "activating", "ControlGroup": "/", "Type": "oneshot",
                "KillMode": "control-group", "InvocationID": "fixture",
                "ExecMainStartTimestampMonotonic": str(starts[cwd.name]),
                "Environment": f"PYTHONPATH={pin}",
            },
        }
        if wrong_queued_pin and cwd.name == sha:
            rows["mishe-next-due-fixture.service"] = {
                "pending_timer": True, "Environment": f"PYTHONPATH={old_source / 'src'}",
            }
        monkeypatch.setattr(consumer_fence, "inventory", lambda *args: rows)
        try:
            pin_observation.drain_old(home, int(env["MISHE_PIN_CUTOFF_US"]), timeout=0, inventory=lambda h: rows)
            consumer_fence.verify_future(home, pin, {})
        except ValueError as exc:
            return {"code": 1, "output": str(exc)}
        return {"code": 0, "output": "new invocation accepted"}

    result = p.promote(
        home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
        previous=old, probe=probe, reviewer=lambda *args: None, closure=lambda *args: None,
    )

    reading = signal_store.recorded(home, "moving-pin-delivery")
    if wrong_queued_pin:
        cause = "active or queued consumer has wrong pin: mishe-next-due-fixture.service"
        assert result["observe"] == {"code": 1, "output": cause}
        assert result["phase"] == "rolled-back", result["rollback_probe"]
        assert p.pin_revision(home) == old
        assert reading["value"] == "FAILED"
        assert cause in (home / "signals/moving-pin-delivery.detail").read_text()
    else:
        assert result["phase"] == "delivered", result["observe"]
        assert p.pin_revision(home) == sha
        assert reading["value"] == "VERIFIED"


def test_failed_restore_is_unknown(tree):
    repo,home,old,sha=tree
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,activate=lambda *a: None,probe=lambda *a,**k:dict(code=1,output="bad"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="UNKNOWN"
    assert r["rollback_probe"]["code"]==1


def test_failed_unit_restore_still_returns_the_pin(tree, monkeypatch):
    # 2026-12-10: restore_configuration ran before point(), so a restore error skipped the pin
    # move and left runtime/current on the release whose observation had just failed.
    from mishe_tauftauf import runtime_cli
    repo,home,old,sha=tree
    p.point(home,p.materialize(home,repo,old))
    monkeypatch.setattr(runtime_cli,"default_pythonpath",lambda: str(p.current_link(home)/"src"))
    monkeypatch.setattr(runtime_cli,"run_units",lambda *a: None)
    monkeypatch.setattr(p,"config_paths",lambda home:[home/"units-installed"])
    monkeypatch.setattr(p,"reload_units",lambda: None)
    monkeypatch.setattr(p,"ensure_dual_probe",lambda home: None)
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a: {"result":"success"})
    def boom(home, before): raise ValueError("unit configuration could not be restored")
    monkeypatch.setattr(p,"restore_configuration",boom)
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,probe=lambda *a,**k:dict(code=1,output="bad"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    assert p.pin_revision(home)==old
    assert r["rollback_error"]=="unit configuration could not be restored"
    assert r["phase"]=="UNKNOWN"    # the pin's probe failed here; a restore error alone also keeps UNKNOWN

def test_activation_runtime_error_rolls_back_and_names_the_failure(tree, monkeypatch):
    # 2026-12-15 fa80f1d3 and cf567b0d1: ensure_dual_probe raised RuntimeError ("root-fs probe not
    # running from its installed unit") after the pin flipped. The rollback handler caught only
    # (OSError, ValueError, SubprocessError), so the error escaped, no rollback ran, the record
    # stayed "activating" forever and the CLI exited 2. Any activation failure must roll back.
    from mishe_tauftauf import runtime_cli
    repo,home,old,sha=tree
    p.point(home,p.materialize(home,repo,old))
    monkeypatch.setattr(runtime_cli,"default_pythonpath",lambda: str(p.current_link(home)/"src"))
    monkeypatch.setattr(runtime_cli,"run_units",lambda *a: None)
    monkeypatch.setattr(p,"config_paths",lambda home:[home/"units-installed"])
    monkeypatch.setattr(p,"reload_units",lambda: None)
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a: {"result":"success"})
    def boom(home_, unit_dir=None):
        raise RuntimeError("root-fs probe not running from its installed unit: {}")
    monkeypatch.setattr(p,"ensure_dual_probe",boom)
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    assert p.pin_revision(home)==old
    assert r["phase"] in ("rolled-back","UNKNOWN"), r["phase"]
    assert "root-fs probe" in r["failure"]


@pytest.mark.parametrize("path", ["README.md", "docs/page.md", "src/mishe_tauftauf/producers.py",
                                  "tests/test_release_promotion.py"])
def test_admitted_paths_are_ordinary(path):
    from mishe_tauftauf import work_boundary as b
    assert b.release_classification([path]) == "ordinary"


@pytest.mark.parametrize("path", ["AGENTS.md", "src/mishe_tauftauf/seed_agent_contract.md",
                                  "src/mishe_tauftauf/wake.py", "src/mishe_tauftauf/release_promotion.py",
                                  "duties.json", "unknown/new.py", "README.markdown", "docs/page.txt"])
def test_there_is_no_strong_path_every_change_is_ordinary(path):
    from mishe_tauftauf import work_boundary as b
    assert b.release_classification([path]) == "ordinary"
    assert b.release_classification(["README.md", path]) == "ordinary"
    assert b.release_classification([]) == "ordinary"


def test_every_admitted_path_is_exact_not_by_extension():
    from mishe_tauftauf import work_boundary as b
    assert "README.md" in b.ORDINARY_PATHS
    assert "README.txt" not in b.ORDINARY_PATHS
    assert "docs/README.md" not in b.ORDINARY_PATHS
    assert b.release_classification(["docs/README.md"]) == "ordinary"  # admitted by the docs/*.md rule


def test_ordinary_reviewer_outage_does_not_block(tree):
    repo,home,old,sha=tree
    def unavailable(*a): raise ValueError("offline")
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,activate=lambda *a:None,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=unavailable,closure=lambda *a:None)
    assert r["phase"]=="delivered" and r["review_pending"]
    assert r["tests_passed"] and r["observed"]


def test_readme_only_release_delivers_with_review_pending(tree):
    repo,home,old,sha=tree
    (repo/"README.md").write_text("reader front page")
    git(repo,"add",".");git(repo,"commit","-qm","readme")
    readme=git(repo,"rev-parse","HEAD")
    def unavailable(*a): raise ValueError("offline")
    r=p.promote(home,repo,readme,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,activate=lambda *a:None,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=unavailable,closure=lambda *a:None)
    assert r["phase"]=="delivered"
    assert r["classification"]=="ordinary"
    assert r["review_pending"]
    assert r["tests_passed"] and r["observed"]


def test_dirty_untracked_module_cannot_enter_release(tree):
    repo,home,old,sha=tree
    (repo/"untracked.py").write_text("secret=1")
    source=p.materialize(home,repo,sha)
    assert not (source/"untracked.py").exists()
    assert (source/"docs/page.md").read_text()=="new"


def test_release_mutation_during_check_cannot_promote(tree):
    repo,home,old,sha=tree
    with pytest.raises(ValueError,match="source changed"):
        p.promote(home,repo,sha,check=[sys.executable,"-c","from pathlib import Path; Path(\"docs/page.md\").write_text(\"mutated\")"],
          observe=["probe"], previous=old,activate=lambda *a:None,closure=lambda *a:None)


def test_running_wake_retains_pin(tree):
    repo,home,old,sha=tree
    before=time.time()
    with p.delivery_lock(home):
        with pytest.raises(ValueError,match="dispatch lock"):
            p.promote(home,repo,sha,check=[sys.executable,"-c","pass"],observe=["probe"],previous=old,
                      activate=lambda *a:None,closure=lambda *a:None)
    # checks/pin-delivery.py ages "waiting-for-wakes" from this stamp, not from created_at:
    # a healthy wait (patience 600s + wait_s 2400s) plus the check stage outlives --stuck-min.
    records=[read_json(path) for path in (home/"work/releases").glob("*.json")]
    assert before <= records[0]["waiting_since"] <= time.time()


def test_a_refused_delivery_admission_is_recorded_as_a_dead_run(tree):
    # 2026-11-18 06:13Z: the cadence promotion of 0148ab3e and an admitted delivery request
    # reached the dispatch lock in the same second. The refusal was a plain ValueError, so
    # `except DeliveryBusy` missed it and the record stayed "waiting-for-wakes" — GREEN in
    # checks/pin-delivery.py — for a process that had already exited.
    from mishe_tauftauf import delivery_requests
    repo,home,old,sha=tree
    write_json(delivery_requests.admission_path(home), dict(token="other-request", pid=os.getpid(), at=time.time()))
    with pytest.raises(delivery_requests.DeliveryOwned, match="admission is owned"):
        p.promote(home,repo,sha,check=[sys.executable,"-c","pass"],observe=["probe"],previous=old,
                  activate=lambda *a:None,closure=lambda *a:None)
    records=[read_json(path) for path in (home/"work/releases").glob("*.json")]
    assert [record["phase"] for record in records]==["delivery-busy"]
    assert "admission is owned" in records[0]["failure"]


def test_a_pin_that_moved_during_the_check_cannot_be_overwritten(tree):
    # The check stage deliberately runs without the delivery lock, so a request promotion consumed
    # by a wake and the cadence promotion can check at the same time. The first one to activate moves
    # the pin; the second must refuse before any effect instead of re-pointing consumers at an older
    # sha (and, on a failed probe, rolling the pin back past a delivery that already succeeded).
    repo,home,old,sha=tree
    newer=home/"releases"/("f"*40); newer.mkdir(parents=True)
    link=home/"runtime"/"current"
    script=(f"import os; os.makedirs({str(link.parent)!r}, exist_ok=True); "
            f"tmp={str(link)!r}+'.tmp'; os.symlink({str(newer)!r}, tmp); os.replace(tmp, {str(link)!r})")
    activated=[]
    r=p.promote(home,repo,sha,check=[sys.executable,"-c",script],observe=["probe"],previous=old,
                activate=lambda *a:activated.append(a),probe=lambda *a,**k:dict(code=0,output=""),
                reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="delivery-busy"
    assert "the pin moved to ffffffff" in r["failure"]
    assert activated==[]
    assert Path(os.path.realpath(link)).name=="f"*40


def test_a_pin_still_naming_previous_activates(tree):
    repo,home,old,sha=tree
    pin=home/"releases"/old; pin.mkdir(parents=True)
    link=home/"runtime"/"current"; link.parent.mkdir(parents=True, exist_ok=True); os.symlink(pin, link)
    seen=[]
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","pass"],observe=["probe"],previous=old,
                activate=lambda source,target:seen.append(target),probe=lambda *a,**k:dict(code=0,output=""),
                reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="delivered" and seen==[sha]


def test_default_review_enqueue_uses_sha_and_retains_pending(tree, monkeypatch):
    repo,home,old,sha=tree
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kwargs:calls.append(argv))
    p.enqueue_review(home,dict(sha=sha,id="release",source=str(repo)))
    assert sha[:12] in calls[0][3]
    # The unit runs the pin's code and merges its verdict with it; the release
    # under review is only the patch data (see _review_pythonpath).
    assert f"--setenv=PYTHONPATH={home / 'runtime/current/src'}" in calls[0]
    assert f"--setenv=MISHE_SEED_HOME={home}" in calls[0]
    assert "--slice=mishe-plants.slice" in calls[0]
    assert read_json(home/"work/reviews"/f"{sha}.json")["state"]=="pending"


def test_sibling_site_review_units_use_its_prefix_and_slice(tree, monkeypatch):
    # A sibling site shares the one user manager: its review units must carry
    # the site's own prefix so the host own-slice drop-in matches them, and run
    # in its own plants slice, never the main plant's (drift-across-sites,
    # 2026-12-26 06:31Z).
    repo,home,old,sha=tree
    write_json(home/"plant.json",{"prefix":"tgft"})
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kwargs:calls.append(argv))
    p.enqueue_review(home,dict(sha=sha,id="release",source=str(repo)))
    assert f"--unit=tgft-release-review-{sha[:12]}" in calls[0]
    assert "--slice=tgft-plants.slice" in calls[0]
    assert not any(a.startswith("--slice=mishe-") for a in calls[0])
    launched=[]
    p.schedule_review_retry(home,dict(id="old",sha=sha,previous=old,source=str(repo)),
                            due=time.time()+60,runner=lambda argv,**kw:launched.append(argv))
    assert any(a.startswith(f"--unit=tgft-release-review-retry-{sha[:12]}-") for a in launched[0])
    assert "--slice=tgft-plants.slice" in launched[0]


def test_review_retry_runs_the_pin_not_the_reviewed_tree(tree):
    # d4297d91's retry merged at 06:35 on 2026-11-18 under its own pre-fix tree,
    # after the pin had moved to the classification fix, and raised a fix/revert
    # obligation for an `unknown`-only review. A retry re-applies the live merge
    # policy, so it runs the pin's code and keeps the release's tree as data.
    repo,home,old,sha=tree
    reviewed=home/"releases"/old
    launched=[]
    p.schedule_review_retry(home,dict(id="old",sha=sha,previous=old,source=str(reviewed)),
                            due=time.time()+60,runner=lambda argv,**kw:launched.append(argv))
    assert f"--setenv=PYTHONPATH={home / 'runtime/current/src'}" in launched[0]
    assert any(a.startswith("--setenv=PATH=") and (".local/bin" in a) for a in launched[0])
    assert str(reviewed) not in " ".join(launched[0])


def test_oneshot_observation_uses_retained_start_stamp_not_empty_invocation_id(monkeypatch):
    from mishe_tauftauf import work_boundary as b
    stamp=["10"]
    def output(argv,**kwargs):
        values={"ActiveState":"inactive", "Environment":"PYTHONPATH=/release/src", "InvocationID":"",
                "ExecMainStartTimestampMonotonic":stamp[0], "ExecMainStatus":"0", "Result":"success"}
        return values[argv[-2]]+"\n"
    monkeypatch.setattr(b.subprocess,"check_output",output)
    monkeypatch.setattr(b.subprocess,"run",lambda *a,**k:stamp.__setitem__(0,"20"))
    assert b.invoke_arm_consumer(Path("/release/src"))["started_monotonic"]=="20"


def test_arm_consumer_names_the_host_latch_when_the_start_is_condition_skipped(monkeypatch):
    # 22b38d71 promotion 03:05Z: the guard tripped, start was condition-skipped (exit 0, nothing
    # ran) and the check reported a generic UNKNOWN. The latch must be the named cause.
    from mishe_tauftauf import work_boundary as b
    def output(argv,**kwargs):
        values={"ActiveState":"inactive", "Environment":"PYTHONPATH=/release/src",
                "ExecMainStartTimestampMonotonic":"10", "ExecMainStatus":"0", "Result":"success",
                "ConditionResult":"no", "LoadState":"loaded"}
        return values[argv[-2]]+"\n"
    monkeypatch.setattr(b.subprocess,"check_output",output)
    monkeypatch.setattr(b.subprocess,"run",lambda *a,**k:None)   # start exits 0, runs nothing
    with pytest.raises(ValueError,match="host containment guard is latched"):
        b.invoke_arm_consumer(Path("/release/src"))


def test_arm_consumer_unknown_unit_is_not_named_the_host_latch(monkeypatch):
    # Measured 2026-12-16: an unknown unit reports ConditionResult=no too
    # (LoadState=not-found), so the latch wording must require LoadState=loaded.
    from mishe_tauftauf import work_boundary as b
    def output(argv,**kwargs):
        values={"ActiveState":"inactive", "Environment":"PYTHONPATH=/release/src",
                "ExecMainStartTimestampMonotonic":"10", "ExecMainStatus":"0", "Result":"success",
                "ConditionResult":"no", "LoadState":"not-found"}
        return values[argv[-2]]+"\n"
    monkeypatch.setattr(b.subprocess,"check_output",output)
    monkeypatch.setattr(b.subprocess,"run",lambda *a,**k:None)
    with pytest.raises(ValueError,match="fresh arm consumer invocation was not observed successful"):
        b.invoke_arm_consumer(Path("/release/src"))


def test_partial_default_activation_removes_new_config_files(tree,monkeypatch):
    repo,home,old,sha=tree
    oldfile=home/"old.service";oldfile.write_text("old")
    newfile=home/"new.service"
    monkeypatch.setattr(p,"config_paths",lambda h:[x for x in (oldfile,newfile) if x.exists()])
    from mishe_tauftauf import runtime_cli
    monkeypatch.setattr(runtime_cli,"default_pythonpath",lambda:str(home/"releases"/old/"src"))
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a:dict(result="success"))
    def broken(*args):
        oldfile.write_text("new");newfile.write_text("created");raise ValueError("partial activation")
    monkeypatch.setattr(p,"activate",broken)
    monkeypatch.setattr(p,"reload_units",lambda:None)
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],previous=old,
        probe=lambda *a,**k:dict(code=0,output="old consumer"),closure=lambda *a:None)
    assert r["phase"]=="rolled-back"
    assert oldfile.read_text()=="old"
    assert not newfile.exists()


def test_probe_failure_names_the_probes_own_line_in_the_signal_detail(tree):
    """A rollback's published detail must carry the cause, not just "functional probe failed".

    2026-11-17: the 0c567f9d detail read only "functional probe failed" while the record held
    "pin observation failed: cgroup enumeration missing: <unit>", so a subscriber could not tell a
    vanished consumer cgroup from a broken release without opening the record by hand.
    """
    repo,home,old,sha=tree; pins=[old]
    from mishe_tauftauf import signal_store
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    cause="pin observation failed: cgroup enumeration missing: /mishe-plants.slice/mishe-x.service"
    def activate(source, target): pins[0]=target
    def probe(argv, **kw):
        return dict(code=1, output=cause + "\n") if pins[0]==sha else dict(code=0, output="ok\n")
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],previous=old,
                activate=activate,probe=probe,reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="rolled-back"
    assert r["failure"] == "functional probe failed: " + cause
    assert p.outcome_detail(r) == f"moving-pin-delivery: {sha[:8]} rolled-back: functional probe failed: {cause}"
    assert (home/"signals/moving-pin-delivery.detail").read_text().strip() == p.outcome_detail(r)


def test_observe_probes_cover_the_composed_drain_bound(tree):
    """A compose-timeout kill in the delivery path records a correct pin as failed and rolls it back.

    pin_observation.observe drains old invocations, arms once more then waits for stale ones; review
    of fcde6977 found the subprocess kill below that whole composition. Every observe probe in the
    delivery path, including the rollback probe, must carry the full bound.
    """
    from mishe_tauftauf import consumer_fence, wall_patch
    composed = (2 * consumer_fence.DRAIN_TIMEOUT_S
                + wall_patch.OBSERVE_ARM_S + wall_patch.OBSERVE_FIXED_MARGIN_S)
    assert p.OBSERVE_TIMEOUT_S >= composed
    assert p.OBSERVE_TIMEOUT_S > wall_patch.OBSERVE_BUDGET_S  # kill is a hang net, not the enforced bound
    repo,home,old,sha=tree
    timeouts=[]
    def probe(argv, **kw):
        timeouts.append(kw.get("timeout"))
        return dict(code=1 if len(timeouts)==1 else 0, output="probe\n")  # fail forward, pass rollback
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],previous=old,
                activate=lambda *a:None,probe=probe,reviewer=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="rolled-back"
    assert len(timeouts)==2
    assert all(t is not None and t >= composed for t in timeouts)


def test_async_review_cannot_overwrite_completed_revert(tree,monkeypatch):
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="review-race"
    from mishe_tauftauf.state_files import write_json
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),
        paths=["docs/page.md"],check=dict(output="passed",code=0),config_before={},config_after={},observe_argv=["probe"],owner="docs",review_pending=True))
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    monkeypatch.setattr(p,"reload_units",lambda:None)
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a:dict(result="success"))
    monkeypatch.setattr(p,"run",lambda *a,**k:dict(code=0,output="restored"))
    def reviewer(*args):
        assert p.revert(home,identity)["phase"]=="reverted"
        return dict(clear=True,response={})
    monkeypatch.setattr(p.wall_patch,"review",reviewer)
    p.review(home,identity)
    final=read_json(p.record_path(home,identity))
    assert final["phase"]=="reverted"
    assert final["revert_probe"]["output"]=="restored"
    assert final["review"]["clear"] is True


def test_ordinary_review_supplies_retained_recovery_evidence(tree,monkeypatch):
    # Measured cause: reviewers answered "unknown" for clean ordinary releases
    # (8ad57e3f, ac94997b) because the request asked for a pre-activation delivery
    # plan the ordinary path never carries. Supply the retained recovery evidence.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="recovery-evidence"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        observe_argv=["probe"],observe=dict(code=0,output="ok"),rollback_available=True,review_pending=True))
    seen={}
    def reviewer(home_arg,patch):
        seen["patch"]=patch;return dict(clear=True,response={})
    monkeypatch.setattr(p.wall_patch,"review",reviewer)
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    recovery=seen["patch"]["recovery"]
    assert recovery["previous"]==old
    assert recovery["observation_argv"]==["probe"]
    assert recovery["observation_code"]==0
    assert recovery["observation_output"]=="ok"
    assert recovery["rollback_available"] is True
    assert recovery["revert_argv"][-2:]==["--id",identity]
    assert "delivery_plan" not in seen["patch"]


def test_ordinary_review_carries_the_release_commit_intent(tree,monkeypatch):
    # Measured on ac94997b: the reviewer could not judge the intent behind a
    # comment the diff alone did not explain, because the rationale was the same
    # generic line for every ordinary release. Carry the window's own messages.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="intent"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        observe_argv=["probe"],observe=dict(code=0,output="ok"),review_pending=True))
    seen={}
    monkeypatch.setattr(p.wall_patch,"review",lambda h,patch:(seen.__setitem__("patch",patch) or dict(clear=True,response={})))
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    assert "Author intent" in seen["patch"]["rationale"]
    assert "new" in seen["patch"]["rationale"]


def test_ordinary_review_supplies_a_file_the_changed_document_describes(tree,monkeypatch):
    # Measured on the docs releases 19fb7646 and c87cd884: docs/network-view.md
    # describes checks/network-care.py's RED/UNKNOWN rules, but review() supplied
    # only record["paths"], so the reviewer could not trace the documented arms to
    # code and answered "unknown". A changed file that names an existing repo file
    # must carry that file's bytes too.
    import base64
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    (source/"checks").mkdir(exist_ok=True)
    (source/"checks"/"care.py").write_text("UPLINK_RED_PER_HOUR = 400\n")
    (source/"docs"/"page.md").write_text("see `checks/care.py` for the rule\n")
    identity="described"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        observe_argv=["probe"],observe=dict(code=0,output="ok"),review_pending=True))
    seen={}
    monkeypatch.setattr(p.wall_patch,"review",lambda h,patch:(seen.__setitem__("patch",patch) or dict(clear=True,response={})))
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    described=seen["patch"]["files"]["checks/care.py"]
    assert described["before"]==described["after"]
    assert "UPLINK_RED_PER_HOUR = 400" in base64.b64decode(described["after"]["bytes"]).decode()


def test_ordinary_review_can_omit_large_unchanged_document_reference(tree, monkeypatch):
    repo, home, old, sha = tree
    source = p.materialize(home, repo, sha)
    p.materialize(home, repo, old)
    reference = "checks/care.py"
    (source / reference).parent.mkdir(exist_ok=True)
    (source / reference).write_text(f"RULE = {'x' * 120_000!r}\n")
    (source / "docs/page.md").write_text(f"See `{reference}` for the rule.\n")
    (home / "patch-review.json").write_text(json.dumps({"command": ["reviewer"]}))
    identity = "described-over-budget"
    write_json(p.record_path(home, identity), dict(
        id=identity, sha=sha, previous=old, phase="delivered", source=str(source),
        paths=["docs/page.md"], check=dict(output="pass", code=0), review_pending=True,
    ))
    monkeypatch.setattr(p.wall_patch, "MAX_REVIEW_REQUEST_BYTES", 100_000)
    seen = {}

    def reviewer(command, encoded, timeout):
        assert len(encoded) <= 100_000
        request = json.loads(encoded)
        seen.update(request["context"])
        return json.dumps({
            "version": 1, "input_hash": request["input_hash"],
            "results": [{"id": "PATCH", "verdict": "unknown",
                         "reason": "Reference omitted", "evidence": []}],
        }).encode()

    monkeypatch.setattr(p.wall_patch, "_worker", reviewer)
    monkeypatch.setattr(p, "schedule_review_retry_if_needed", lambda *args: None)
    assert p.review(home, identity)["phase"] == "reviewed"
    assert list(seen["patch"]["files"]) == ["docs/page.md"]
    # docs/page.md changed from "old", so its diff carries the new text and
    # after_text is omitted (it would repeat the diff); the named reference is
    # still visible to the reviewer in the diff.
    assert reference in seen["patch"]["files"]["docs/page.md"]["source_diff"]
    assert reference in seen["patch"]["context_modules"]["omitted_over_limit"]
    assert seen["context_complete"] is False
    assert read_json(p.record_path(home, identity))["review_state"] == "inconclusive"


def test_described_paths_cannot_escape_the_release_tree(tmp_path):
    # A changed page may spell a path token with embedded `..`. Resolving it
    # against the release tree must never pull a real file from OUTSIDE that
    # tree into the review: the reviewer is an external model, so those bytes
    # would leave the host, and the adapter promises repo-relative resolution.
    root = tmp_path
    source = root / "release"; source.mkdir()
    (source / "docs").mkdir(); (source / "checks").mkdir()
    (source / "checks" / "care.py").write_text("KEEP = 1\n")
    (root / "secret.json").write_text('{"secret": true}\n')
    (source / "docs" / "page.md").write_text(
        "see `checks/care.py` and `docs/../../secret.json` for the rule\n")
    assert p._described_paths(source, ["docs/page.md"], []) == ["checks/care.py"]


def test_described_paths_resolve_a_bare_page_name_and_a_dotted_module(tmp_path):
    # Measured 2026-12-08 on the owed reviews: a page writes `mesh.md` for
    # docs/mesh.md and `mishe_tauftauf.wall_patch.review` for wall_patch.py, and
    # the path-token rule saw neither, so the reviewer was asked to judge the
    # prose without the code it describes. A bare name joins only when exactly
    # one file carries it, and a dotted function name resolves to its module.
    source = tmp_path / "release"
    (source / "docs").mkdir(parents=True)
    (source / "src" / "mishe_tauftauf").mkdir(parents=True)
    (source / "docs" / "mesh.md").write_text("# mesh\n")
    (source / "docs" / "other.md").write_text("# other\n")
    (source / "src" / "mishe_tauftauf" / "wall_patch.py").write_text("def review():\n    pass\n")
    (source / "docs" / "page.md").write_text(
        "see `mesh.md` and `mishe_tauftauf.wall_patch.review`; also `other.md`\n")
    got = p._described_paths(source, ["docs/page.md"], [])
    assert "docs/mesh.md" in got
    assert "src/mishe_tauftauf/wall_patch.py" in got
    assert not any(name.startswith("src/mishe_tauftauf/wall_patch/") for name in got)


def test_described_paths_drop_an_ambiguous_bare_page_name(tmp_path):
    # Two files named `mesh.md`: the reader cannot know which one the page
    # meant, so neither joins rather than guessing one.
    source = tmp_path / "release"
    (source / "docs").mkdir(parents=True)
    (source / "notes").mkdir()
    (source / "docs" / "mesh.md").write_text("# mesh\n")
    (source / "notes" / "mesh.md").write_text("# mesh notes\n")
    (source / "docs" / "page.md").write_text("see `mesh.md`\n")
    assert p._described_paths(source, ["docs/page.md"], []) == []


def test_described_paths_read_a_non_page_file_that_names_code(tmp_path):
    # A changed tool or check, not only a Markdown page, can name code it does
    # not change: tools/wake_view.py says its outcome classes match
    # checks/wake-waste.py:classify. Measured 2026-12-08 on release a5504a5f:
    # with pages only, nothing joined and the reviewer answered "insufficient
    # context ... checks/wake-waste.py is not in the supplied bytes"; with this
    # file the check joins as an unchanged entry. Non-UTF-8 bytes still drop.
    source = tmp_path / "release"
    (source / "tools").mkdir(parents=True)
    (source / "checks").mkdir()
    (source / "checks" / "waste.py").write_text("KEEP = 1\n")
    (source / "checks" / "blob.py").write_bytes(b"\xff\xfe\x00")
    (source / "tools" / "view.py").write_text("see `checks/waste.py` and `checks/blob.py`\n")
    assert p._described_paths(source, ["tools/view.py"], []) == ["checks/waste.py"]


def test_described_paths_keep_code_ahead_of_a_long_run_of_prose(tmp_path):
    # 16 of the 21 live release trees reached the old hard cap of 12 in
    # first-appearance order (2026-12-09), so a page's prose references could
    # spend the whole allowance before the module a reviewer needs. Code ranks
    # first and the byte budget, not a count, bounds the addition.
    source = tmp_path / "release"
    (source / "docs").mkdir(parents=True)
    (source / "checks").mkdir()
    (source / "checks" / "care.py").write_text("KEEP = 1\n")
    for n in range(15):
        (source / "docs" / f"page{n}.md").write_text(f"# page {n}\n")
    names = " ".join(f"`page{n}.md`" for n in range(15))
    (source / "docs" / "index.md").write_text(f"{names} then `checks/care.py`\n")
    got = p._described_paths(source, ["docs/index.md"], [])
    assert got[0] == "checks/care.py"
    assert len(got) == 16


def test_ordinary_review_drops_a_described_file_that_is_not_utf8(tree,monkeypatch):
    # wall_patch.review reads every entry as UTF-8, so a described file with
    # non-UTF-8 bytes would raise UnicodeDecodeError there and lose the whole
    # review as a review_error. It must be dropped, not handed over, so the
    # review still runs and only the decodable file joins it.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    (source/"checks").mkdir(exist_ok=True)
    (source/"checks"/"care.py").write_text("UPLINK_RED_PER_HOUR = 400\n")
    (source/"checks"/"blob.py").write_bytes(b"\xff\xfeKEEP = 1\n")
    (source/"docs"/"page.md").write_text("see `checks/care.py` and `checks/blob.py`\n")
    identity="described-binary"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        observe_argv=["probe"],observe=dict(code=0,output="ok"),review_pending=True))
    seen={}
    monkeypatch.setattr(p.wall_patch,"review",lambda h,patch:(seen.__setitem__("patch",patch) or dict(clear=True,response={})))
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    assert "checks/care.py" in seen["patch"]["files"]
    assert "checks/blob.py" not in seen["patch"]["files"]


def test_release_intent_is_empty_when_the_worktree_is_gone(tmp_path):
    assert p._release_intent(tmp_path/"missing","a","b",["docs/page.md"])==""


def test_release_intent_reads_the_shared_checkout_when_the_release_tree_is_pruned(tree):
    # 88 of 91 inconclusive review records had a pruned release worktree, so the
    # intent silently became "". The shared checkout still holds the commits.
    repo,home,old,sha=tree
    assert "new" in p._release_intent(home/"releases"/sha,old,sha,["docs/page.md"],repo)
    assert p._release_intent(home/"releases"/sha,old,sha,["docs/page.md"])==""


def test_release_intent_names_only_commits_that_touch_a_reviewed_path(tree):
    # 7fd9252b reviewed docs/operating.md, but its window held commits about
    # checks/ code the reviewer was never given. Those messages must not reach it.
    repo,home,old,sha=tree
    assert "new" in p._release_intent(home/"releases"/sha,old,sha,["docs/page.md"],repo)
    assert p._release_intent(home/"releases"/sha,old,sha,["checks/other.py"],repo)==""
    assert p._release_intent(home/"releases"/sha,old,sha,[],repo)==""


def test_commit_intent_text_drops_attribution_trailers():
    from mishe_tauftauf.git_base_text import commit_intent_text
    raw=("abc123 push hook: name the wake-end check\n\nThe unit is the mechanism.\n\n"
         "Mishe-Wake: wake-x\nMishe-Role: genome\nCo-Authored-By: Claude <n@x>\n")
    text=commit_intent_text(raw)
    assert "push hook: name the wake-end check" in text and "The unit is the mechanism." in text
    assert "Mishe-Wake" not in text and "Mishe-Role" not in text and "Co-Authored-By" not in text


def test_git_base_text_reads_rev_parse_and_log_time():
    from mishe_tauftauf.git_base_text import first_line, unix_times
    assert first_line("abc123\n") == "abc123"
    # a failed read answers "" on stderr, never a sha-shaped fragment
    assert first_line("") == "" and first_line("\n \n") == ""
    assert unix_times("1700000300\n1700000100\n\nnot-a-time\n") == [1700000100, 1700000300]
    assert unix_times("") == []


def test_revert_rereads_review_completed_before_lock_acquisition(tree,monkeypatch):
    from contextlib import contextmanager
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree;p.materialize(home,repo,old)
    identity="inverse-race";path=p.record_path(home,identity)
    write_json(path,dict(id=identity,sha=sha,previous=old,phase="delivered",config_before={},config_after={},observe_argv=["probe"],review_pending=True))
    @contextmanager
    def lock(*args):
        current=read_json(path);current.update(review_pending=False,review=dict(clear=True));write_json(path,current)
        yield
    monkeypatch.setattr(p,"delivery_lock",lock)
    monkeypatch.setattr(p,"config_paths",lambda *a:[]);monkeypatch.setattr(p,"reload_units",lambda:None)
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a:dict(result="success"))
    monkeypatch.setattr(p,"run",lambda *a,**k:dict(code=0,output="restored"))
    r=p.revert(home,identity)
    assert r["phase"]=="reverted" and r["review_pending"] is False and r["review"]["clear"]


def test_explicit_retry_after_reviewer_error_preserves_failed_attempt(tree,monkeypatch):
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="review-retry"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    calls=[]
    def reviewer(*args):
        calls.append(1)
        if len(calls)==1: raise ValueError("temporary outage")
        return dict(clear=True)
    monkeypatch.setattr(p.wall_patch,"review",reviewer)
    assert p.review(home,identity)["phase"]=="review-pending"
    armed=read_json(p.record_path(home,identity))
    assert p.review(home,identity)["phase"]=="reviewed"
    assert len(calls)==2
    assert list((home/"work/reviews").glob("*.failed-attempt.json"))
    # A failed review used to be stranded: a later attempt had to be started by
    # hand. The first failure now schedules one delayed re-run; the success does not.
    retries=[argv for argv in launched if any("review-retry" in str(a) for a in argv)]
    assert len(retries)==1
    assert f"--on-calendar={p._calendar_time(armed['review_retry_due'])}" in retries[0]
    assert not any(a.startswith("--on-active=") for a in retries[0])
    assert retries[0][-4:]==["release","review","--id",identity]
    assert armed["review_retry_state"]=="scheduled in 1800s"
    # The merged verdict makes the pending rung moot and clears it.
    record=read_json(p.record_path(home,identity))
    assert "review_retry_due" not in record and "review_retry_state" not in record


def test_deferred_review_error_merge_schedules_the_retry(tree,monkeypatch):
    # A wake can hold the dispatch lock when a failed review persists its result;
    # merge_review then writes merge_error and returns. The work-watch poll merges
    # later through merge_reviews, and must schedule the retry itself: before this
    # the deferred merge recorded review_error and left review_pending true with no
    # retry unit, stranding the release exactly as the in-process path used to.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="deferred-retry"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="reviewer quota spent"),merged=False))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_error"]=="reviewer quota spent" and record["review_pending"] is True
    retries=[argv for argv in launched if any("review-retry" in str(a) for a in argv)]
    assert len(retries)==1
    assert f"--on-calendar={p._calendar_time(record['review_retry_due'])}" in retries[0]
    assert record["review_retry_state"]=="scheduled in 1800s"


def test_payment_refusal_does_not_arm_another_review_rung(tree,monkeypatch):
    # A past-due subscription cannot pay for the next call, so every rung on the
    # same reviewer repeats the failure. Measured 2026-12-01: 11 of 35 pending
    # releases carried this refusal and kept arming 3600s rungs for it. The
    # record stays review_pending (the backlog still reports it) and a later
    # successful review re-arms the ladder normally.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="payment-blocked"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="patch reader failed: reviewer exited 1; Claude Code can't use your Claude subscription, usually because a payment is past due"),merged=False))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_pending"] is True
    assert record["review_retry_state"]=="blocked: payment"
    # Exactly one slow probe, not a 1800s rung; nothing else would re-run the review
    # once payment is restored, so the probe is the only way back.
    assert record["review_retry_due"]>=time.time()+p.REVIEW_PAYMENT_PROBE_S-60
    probes=[argv for argv in launched if any("review-retry" in str(a) for a in argv)]
    assert len(probes)==1
    assert probes[0][-4:]==["release","review","--id",identity]
    assert f"--on-calendar={p._calendar_time(record['review_retry_due'])}" in probes[0]
    # A repeated merge of the same refusal while the probe is pending arms nothing new.
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="payment is past due"),merged=False))
    p.merge_reviews(home)
    assert len([argv for argv in launched if any("review-retry" in str(a) for a in argv)])==1


def test_payment_probe_refused_again_arms_the_next_probe(tree,monkeypatch):
    # The probe fires, payment is still past due, and the review merges the refusal
    # again: the record must get a new probe once the old one's deadline has passed,
    # and the refusal must not count as a ladder rung.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="payment-probe-again"
    old_due=time.time()-10
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True,
        review_error="payment is past due",review_retry_state="blocked: payment",review_retry_due=old_due))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="payment is past due"),merged=False))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_retry_state"]=="blocked: payment"
    assert record["review_retry_due"]>time.time()+p.REVIEW_PAYMENT_PROBE_S-60
    assert record["review_ladder_since"]>=old_due
    probes=[argv for argv in launched if any("review-retry" in str(a) for a in argv)]
    assert len(probes)==1
    assert p.review_retry_delay(home,identity,since=p._ladder_since(record))==p.REVIEW_RETRY_BASE_S


def test_rearm_scan_rearms_a_destroyed_payment_probe(tmp_path,monkeypatch):
    # The probe's transient unit is removed (stop/collect) before it fires. Arming the
    # probe starts a new ladder, so the record's count must start with it: a count left
    # from the old ladder makes the scan compare it with zero archives since the new
    # start, decide the probe was already accepted, and wait for a manual run.
    (tmp_path/"dispatch").mkdir()
    (tmp_path/"work/reviews").mkdir(parents=True)
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    identity="pay-lost"
    now=time.time()
    write_json(p.record_path(tmp_path,identity),
               dict(id=identity,sha="a"*40,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_error="payment is past due",review_retry_attempts=3,
                    review_ladder_since=now-3600))
    write_json(tmp_path/"work/reviews"/f"{identity}.result.json",
               dict(id=identity,result=dict(review_error="payment is past due"),merged=False))
    p.merge_reviews(tmp_path)
    record=read_json(p.record_path(tmp_path,identity))
    assert record["review_retry_state"]=="blocked: payment"
    assert record["review_retry_attempts"]==0 and record["review_ladder_since"]>=now
    # The probe's deadline passes with its unit gone (a stop/collect cycle removed it):
    # the scan must arm the next probe instead of waiting for a manual run.
    record["review_retry_due"]=time.time()-p.REVIEW_RETRY_REARM_GRACE_S-1
    write_json(p.record_path(tmp_path,identity),record)
    calls.clear()
    armed=p.rearm_lost_review_retries(tmp_path,live_units={},stop=lambda names: None)
    assert armed==[identity], armed
    runs=[c for c in calls if c[0]=="systemd-run"]
    assert len(runs)==1 and any(a.startswith("--on-calendar=") for a in runs[0]), runs
    record=read_json(p.record_path(tmp_path,identity))
    assert record["review_retry_due"]>time.time()+p.REVIEW_PAYMENT_PROBE_S-60


def test_payment_refusal_recovery_rearms_the_ladder(tree,monkeypatch):
    # After the payment is settled the same record must not stay fenced off: a
    # merged successful review calls the scheduler again and the ladder works.
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="payment-recovered"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True,review_error="payment is past due"))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="patch reader failed: reviewer exited 1"),merged=False))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_retry_state"]=="scheduled in 1800s" and record["review_retry_due"]
    retries=[argv for argv in launched if any("release" in str(a) for a in argv)]
    assert len(retries)==1


def test_inconclusive_review_records_the_gap_without_a_fix_obligation(tree,monkeypatch):
    # Three delivered releases (4290a757, 2e2d080d, e232e4f0) merged a review whose
    # only row was `unknown` — "insufficient context", no defect named — and each
    # still raised a six-hour fix/revert obligation. Missing evidence is not a
    # finding: record it as inconclusive and ask nobody to repair what the reviewer
    # never alleged.
    from mishe_tauftauf import failure, intentions
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha)
    identity="inconclusive"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,merged=False,result=dict(
        review=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="unknown",
            reason="insufficient context to assess deeper defects",evidence=[])])))))
    sent=[]
    monkeypatch.setattr(failure,"default_notify",lambda home,role,text:sent.append((role,text)))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="inconclusive" and record["review_pending"] is False
    assert intentions.list_(home,"docs")==[] and sent==[]


def test_inconclusive_review_can_be_rerun_and_keeps_the_better_verdict(tree,monkeypatch):
    # 141 delivered releases carried `inconclusive` (unknown-only) with
    # review_pending false, and review() returned early for every one: the only
    # way past it was hand-editing the record. A re-run is now allowed, and a
    # re-run that ranks lower than the recorded verdict is not adopted.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="inconclusive-rerun"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),
        review_pending=False,review_state="inconclusive",
        review=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="unknown")]))))
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    answers=iter([dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="unknown")])),
                  dict(clear=True,response=dict(results=[dict(id="PATCH",verdict="clear")]))])
    monkeypatch.setattr(p.wall_patch,"review",lambda *a:next(answers))
    # A still-inconclusive re-run leaves the recorded verdict unchanged.
    p.review(home,identity)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="inconclusive" and record["review"]["clear"] is False
    # A clear re-run replaces it.
    p.review(home,identity)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="clear" and record["review"]["clear"] is True


def test_a_worse_review_rerun_does_not_erase_a_finding(tree,monkeypatch):
    # A finding (action-needed) re-run into `unknown` is a worse answer to the
    # same question; the record keeps the finding so a re-run cannot hide it.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="finding-rerun"
    finding=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="suspicious")]))
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),
        review_pending=False,review_state="action-needed",review=finding))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,merged=False,result=dict(
        review=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="unknown")])))))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="action-needed" and record["review"]==finding


def _inconclusive_record(home, identity, sha, previous, *, at, rerun=None):
    body = dict(id=identity, sha=sha, previous=previous, phase="delivered",
                owner="docs", source=str(home), paths=["docs/page.md"],
                check=dict(output="pass"), review_pending=False,
                review_state="inconclusive", delivered_at=at,
                review=dict(clear=False, response=dict(results=[dict(id="PATCH", verdict="unknown")])))
    if rerun is not None:
        body["review_rerun"] = rerun
    write_json(p.record_path(home, identity), body)
    return body


def test_inconclusive_rerun_scan_arms_capped_oldest_first_and_claims(tree, monkeypatch):
    repo, _beside, old, sha = tree
    home = repo / ".site"; home.mkdir()
    (home / "work/reviews").mkdir(parents=True, exist_ok=True)
    calls = []
    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(p.subprocess, "run", fake_run)
    # Four candidates, newest first on disk; the scan takes oldest first, cap 3.
    for i, at in enumerate((400.0, 300.0, 200.0, 100.0)):
        _inconclusive_record(home, f"inc-{i}", sha, old, at=at)
    _inconclusive_record(home, "inc-claimed", sha, old, at=50.0, rerun={"scheduled_at": 9_950.0, "attempt": 1})
    armed = p.schedule_inconclusive_reruns(home, clock=lambda: 10_000.0, live_units={})
    assert armed == ["inc-3", "inc-2", "inc-1"], armed
    assert len([c for c in calls if c[0] == "systemd-run"]) == 3
    assert read_json(p.record_path(home, "inc-3"))["review_rerun"]["attempt"] == 1
    assert "review_rerun" not in read_json(p.record_path(home, "inc-0"))
    # A second poll arms the one remaining unclaimed candidate (cap per poll).
    calls.clear()
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 10_001.0, live_units={}) == ["inc-0"]


def test_inconclusive_rerun_claim_is_released_only_when_its_unit_is_gone(tree, monkeypatch):
    repo, _beside, old, sha = tree
    home = repo / ".site"; home.mkdir()
    (home / "work/reviews").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    # Measured 2026-12-13: claims 12.7-13.5 h old with no live unit, so the scan
    # skipped those records forever and nothing re-armed them.
    _inconclusive_record(home, "inc-stranded", sha, old, at=100.0,
                         rerun={"scheduled_at": 9_000.0, "attempt": 1})
    now = 9_000.0 + p.INCONCLUSIVE_RERUN_RELEASE_GRACE_S + 1
    assert p.schedule_inconclusive_reruns(home, clock=lambda: now, live_units={}) == ["inc-stranded"]
    assert read_json(p.record_path(home, "inc-stranded"))["review_rerun"]["attempt"] == 1
    # A claim armed less than the grace ago is still in flight with no unit listed.
    _inconclusive_record(home, "inc-fresh", sha, old, at=200.0,
                         rerun={"scheduled_at": now - p.INCONCLUSIVE_RERUN_RELEASE_GRACE_S + 1, "attempt": 1})
    assert p.schedule_inconclusive_reruns(home, clock=lambda: now, live_units={}) == []
    # A claim whose unit is a live service is a review running now, however old.
    _inconclusive_record(home, "inc-running", sha, old, at=300.0,
                         rerun={"scheduled_at": 1.0, "attempt": 1})
    live = {sha[:12]: {"timers": (), "services": ("mishe-release-review-retry-unit.service",)}}
    assert p.schedule_inconclusive_reruns(home, clock=lambda: now, live_units=live) == []


def test_inconclusive_rerun_scan_respects_attempt_cap_and_pause(tree, monkeypatch):
    repo, _beside, old, sha = tree
    home = repo / ".site"; home.mkdir()
    (home / "work/reviews").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    _inconclusive_record(home, "inc-a", sha, old, at=100.0)
    _inconclusive_record(home, "inc-b", sha, old, at=200.0)
    # inc-a already spent its three attempts; only inc-b is armed.
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {"inc-a": 3}, "unknown_streak": 0, "paused_until": 0.0})
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 5_000.0, live_units={}) == ["inc-b"]
    # Two consecutive unknown answers pause the scan for a day.
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 5_001.0, live_units={}) == []
    p._record_inconclusive_rerun_outcome(home, "inc-b", "inconclusive", clock=lambda: 5_010.0)
    p._record_inconclusive_rerun_outcome(home, "inc-b", "inconclusive", clock=lambda: 5_020.0)
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == 5_020.0 + p.INCONCLUSIVE_RERUN_PAUSE_S
    body = read_json(p.record_path(home, "inc-b"))
    body.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-b"), body)
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 6_000.0, live_units={}) == []
    # After the pause the scan resumes (attempts still under the cap).
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: ledger["paused_until"] + 1, live_units={}) == ["inc-b"]


def test_merged_inconclusive_rerun_consumes_the_claim(tree, monkeypatch):
    repo, home, old, sha = tree
    _inconclusive_record(home, "inc-merge", sha, old, at=100.0,
                         rerun={"scheduled_at": 1.0, "attempt": 1})
    write_json(home / "work/reviews" / "inc-merge.result.json", dict(
        id="inc-merge", merged=False,
        result=dict(review=dict(clear=False, response=dict(results=[dict(id="PATCH", verdict="unknown")])))))
    p.merge_reviews(home)
    record = read_json(p.record_path(home, "inc-merge"))
    assert record["review_state"] == "inconclusive" and "review_rerun" not in record
    assert p._inconclusive_rerun_ledger(home)["attempts"] == {"inc-merge": 1}


def test_a_named_quota_reset_extends_the_pause_past_the_fixed_day(tree):
    # Measured 2026-12-21: three probes refused with "resets Dec 23, 3am (UTC)"
    # while the fixed day pause ran out Dec 22 03:44Z, so the next probes would
    # have met the same refusal. A readable reset is a floor; no reset keeps the day.
    repo, _beside, old, sha = tree
    home = repo / ".site"; home.mkdir()
    (home / "work/reviews").mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc).timestamp()
    reset = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc).timestamp()
    body = _inconclusive_record(home, "inc-quota", sha, old, at=100.0)
    body["review_error"] = "reviewer exited 1; stdout tail \"You've hit your weekly limit · resets Dec 23, 3am (UTC)\""
    write_json(p.record_path(home, "inc-quota"), body)
    for step in (0, 1):
        p._record_inconclusive_rerun_outcome(home, "inc-quota", "inconclusive",
                                            error=body["review_error"],
                                            clock=lambda step=step: now + step)
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == reset + p.REVIEW_QUOTA_RESET_GRACE_S
    # A record with no readable reset still gets the fixed pause.
    body = _inconclusive_record(home, "inc-plain", sha, old, at=200.0)
    write_json(p.record_path(home, "inc-plain"), body)
    later = reset + p.REVIEW_QUOTA_RESET_GRACE_S + 10
    for step in (0, 1):
        p._record_inconclusive_rerun_outcome(home, "inc-plain", "inconclusive",
                                            clock=lambda step=step: later + step)
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == later + 1 + p.INCONCLUSIVE_RERUN_PAUSE_S

def test_builder_change_clears_inconclusive_rerun_pause(tree, monkeypatch):
    # A pause from consecutive unknown answers was measured on the request
    # builder that produced them. A delivered builder change is the one reason
    # to probe again; the same builder stays paused.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    builder = p.review_request_builder_fingerprint()
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {"inc-paused": 1}, "unknown_streak": 0,
                "paused_until": 9_999.0, "paused_builder": "old-builder",
                "paused_reason": "unknown"})
    _inconclusive_record(home, "inc-paused", sha, old, at=100.0)
    write_json(home / "work/reviews" / "inc-paused.result.json", dict(
        id="inc-paused", merged=True, result=dict(review=dict(clear=False, response=dict(results=[
            dict(id="PATCH", verdict="unknown", reason="missing context")])))))
    armed = p.schedule_inconclusive_reruns(home, clock=lambda: 5_000.0, live_units={}, per_poll=10)
    assert armed == ["inc-paused"]
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == 0.0
    assert ledger["paused_builder"] is None
    # Same builder while paused: do not arm.
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {}, "unknown_streak": 0,
                "paused_until": 9_999.0, "paused_builder": builder,
                "paused_reason": "unknown"})
    body = read_json(p.record_path(home, "inc-paused"))
    body.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-paused"), body)
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 5_001.0, live_units={}, per_poll=10) == []


def test_builder_change_does_not_lift_a_quota_reset_pause(tree, monkeypatch):
    # A named provider reset pause holds until the reset reopens even when
    # the request builder changes; only the unknown-streak pause is
    # builder-bound. A pause written by the recorder for a named reset must
    # carry reason "quota" and no builder fingerprint.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {}, "unknown_streak": 0,
                "paused_until": 9_999.0, "paused_builder": None,
                "paused_reason": "quota"})
    _inconclusive_record(home, "inc-quota-paused", sha, old, at=100.0)
    write_json(home / "work/reviews" / "inc-quota-paused.result.json", dict(
        id="inc-quota-paused", merged=True, result=dict(review=dict(clear=False, response=dict(results=[
            dict(id="PATCH", verdict="unknown", reason="missing context")])))))
    assert p.schedule_inconclusive_reruns(home, clock=lambda: 5_000.0, live_units={}, per_poll=10) == []
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == 9_999.0
    now = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc).timestamp()
    reset = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc).timestamp()
    error = "reviewer exited 1; resets Dec 23, 3am (UTC)"
    for step in (0, 1):
        p._record_inconclusive_rerun_outcome(home, "inc-quota-paused", "inconclusive",
                                            error=error, clock=lambda step=step: now + step)
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == reset + p.REVIEW_QUOTA_RESET_GRACE_S
    assert ledger["paused_reason"] == "quota" and ledger["paused_builder"] is None
    body = read_json(p.record_path(home, "inc-quota-paused"))
    body.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-quota-paused"), body)
    assert p.schedule_inconclusive_reruns(home, clock=lambda: now + 1_000.0, live_units={}, per_poll=10) == []


def test_builder_change_keeps_quota_floor_inside_the_fixed_day_pause(tree, monkeypatch):
    # A quota reset sooner than the fixed 24h pause must still hold after a
    # builder change clears the unknown-answer pause: clearing the pause must
    # not zero the quota floor stored alongside it.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc).timestamp()
    reset = datetime(2026, 12, 27, 18, 0, tzinfo=timezone.utc).timestamp()
    error = "reviewer exited 1; resets Dec 27, 6pm (UTC)"
    _inconclusive_record(home, "inc-quota-short", sha, old, at=100.0)
    write_json(home / "work/reviews" / "inc-quota-short.result.json", dict(
        id="inc-quota-short", merged=True, result=dict(review=dict(clear=False, response=dict(results=[
            dict(id="PATCH", verdict="unknown", reason="missing context")])))))
    for step in (0, 1):
        p._record_inconclusive_rerun_outcome(home, "inc-quota-short", "inconclusive",
                                            error=error, clock=lambda step=step: now + step)
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == now + 1 + p.INCONCLUSIVE_RERUN_PAUSE_S
    assert ledger["quota_paused_until"] == reset + p.REVIEW_QUOTA_RESET_GRACE_S
    assert ledger["paused_reason"] == "unknown"
    monkeypatch.setattr(p, "review_request_builder_fingerprint", lambda: "changed-builder")
    assert p.schedule_inconclusive_reruns(home, clock=lambda: now + 3_600.0, live_units={}, per_poll=10) == []
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["paused_until"] == reset + p.REVIEW_QUOTA_RESET_GRACE_S
    assert ledger["paused_reason"] == "quota" and ledger["paused_builder"] is None
    body = read_json(p.record_path(home, "inc-quota-short"))
    body.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-quota-short"), body)
    reopened = reset + p.REVIEW_QUOTA_RESET_GRACE_S + 1
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: reopened, live_units={}, per_poll=10) == ["inc-quota-short"]


def test_legacy_rerun_pause_without_reason_holds_to_its_horizon(tree, monkeypatch):
    # A pause written before paused_reason existed is unattributed: it may have
    # been a quota refusal, so a builder change must not lift it early.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {}, "unknown_streak": 0,
                "paused_until": 9_999.0, "paused_builder": "old-builder"})
    _inconclusive_record(home, "inc-legacy-paused", sha, old, at=100.0)
    write_json(home / "work/reviews" / "inc-legacy-paused.result.json", dict(
        id="inc-legacy-paused", merged=True, result=dict(review=dict(clear=False, response=dict(results=[
            dict(id="PATCH", verdict="unknown", reason="missing context")])))))
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: 5_000.0, live_units={}, per_poll=10) == []
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == 9_999.0



def test_rerun_pause_ignores_a_stale_or_verdict_quota_reset(tree):
    # The reset horizon keeps a stale dated refusal from arming a pause a year
    # out, and a returned verdict is not a refusal even if an earlier probe left
    # a named reset on the record: only the fresh answer fixes the pause length.
    repo, _beside, old, sha = tree
    home = repo / ".site"; home.mkdir()
    (home / "work/reviews").mkdir(parents=True, exist_ok=True)
    now = datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc).timestamp()
    body = _inconclusive_record(home, "inc-stale", sha, old, at=100.0)
    body["review_error"] = "reviewer exited 1; resets Dec 19, 3am (UTC)"
    write_json(p.record_path(home, "inc-stale"), body)
    p._record_inconclusive_rerun_outcome(home, "inc-stale", "inconclusive",
                                        error=body["review_error"], clock=lambda: now)
    p._record_inconclusive_rerun_outcome(home, "inc-stale", "inconclusive",
                                        error=body["review_error"], clock=lambda: now + 1)
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == now + 1 + p.INCONCLUSIVE_RERUN_PAUSE_S
    # Two verdicts while the record on disk still carries a future named reset
    # keep the fixed day, not the stale reset plus grace.
    body = _inconclusive_record(home, "inc-verdict", sha, old, at=200.0)
    body["review_error"] = "reviewer exited 1; resets Dec 23, 3am (UTC)"
    write_json(p.record_path(home, "inc-verdict"), body)
    later = now + 3600
    p._record_inconclusive_rerun_outcome(home, "inc-verdict", "inconclusive", clock=lambda: later)
    p._record_inconclusive_rerun_outcome(home, "inc-verdict", "inconclusive", clock=lambda: later + 1)
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == later + 1 + p.INCONCLUSIVE_RERUN_PAUSE_S


def test_inconclusive_rerun_scan_skips_a_budget_answer_until_the_builder_changes(tree, monkeypatch):
    # A re-run rebuilds the same request, so an answer that says the budget
    # dropped context cannot change under the same builder; the scan must not
    # pay for it again. A delivered builder change (7e04b533d shared caller
    # windows across changed symbols) re-opens it for one probe under the new
    # builder, and the probe's fingerprint keeps an unchanged builder from
    # re-arming it after the answer still names the budget.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    builder = p.review_request_builder_fingerprint()
    _inconclusive_record(home, "inc-starved", sha, old, at=100.0)
    _inconclusive_record(home, "inc-old", sha, old, at=150.0)
    _inconclusive_record(home, "inc-vague", sha, old, at=200.0)
    same_builder = read_json(p.record_path(home, "inc-starved"))
    same_builder["review_rerun_builder"] = builder
    write_json(p.record_path(home, "inc-starved"), same_builder)
    old_builder = read_json(p.record_path(home, "inc-old"))
    old_builder["review_rerun_builder"] = "builder-before-7e04b533d"
    write_json(p.record_path(home, "inc-old"), old_builder)
    for identity in ("inc-starved", "inc-old"):
        write_json(home / "work/reviews" / f"{identity}.result.json", dict(
            id=identity, merged=True, result=dict(review=dict(clear=False, response=dict(results=[
                dict(id="PATCH", verdict="unknown",
                     reason="context_complete is false; the caller module is not in the supplied context")])))))
    write_json(home / "work/reviews" / "inc-vague.result.json", dict(
        id="inc-vague", merged=True, result=dict(review=dict(clear=False, response=dict(results=[
            dict(id="PATCH", verdict="unknown", reason="the rationale is not in the supplied context")])))))
    # inc-starved: budget answer under the current builder, skipped.
    # inc-old: budget answer from an earlier builder, probed once and stamped.
    # inc-vague: no budget word, ordinary re-run.
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: 5_000.0, live_units={}, per_poll=10) == ["inc-old", "inc-vague"]
    assert "review_rerun" not in read_json(p.record_path(home, "inc-starved"))
    reopened = read_json(p.record_path(home, "inc-old"))
    assert reopened["review_rerun"]["attempt"] == 1
    assert reopened["review_rerun_builder"] == builder
    assert read_json(p.record_path(home, "inc-vague"))["review_rerun"]["attempt"] == 1
    # The probe answered and merged without settling; its claim is gone and
    # the same answer still names the budget, but it already probed this builder.
    probed = read_json(p.record_path(home, "inc-old"))
    probed.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-old"), probed)
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: 5_001.0, live_units={}, per_poll=10) == []


def test_a_budget_answer_at_the_attempt_cap_is_probed_once_after_a_builder_change(tree, monkeypatch):
    # A record that spent its three attempts on an older request builder was
    # still capped out after the builder-change re-open landed: the attempt-cap
    # check ran before the changed-builder probe. Measured 2026-12-21 live: 2
    # of the 5 capped inconclusive records (eae8fc1fcd6c, 76d39461180a)
    # answered unknown naming the budget in November, before 7e04b533d. A
    # non-budget answer keeps the cap regardless of builder.
    repo, home, old, sha = tree
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    builder = p.review_request_builder_fingerprint()
    _inconclusive_record(home, "inc-starved-capped", sha, old, at=100.0)
    _inconclusive_record(home, "inc-vague-capped", sha, old, at=200.0)
    for identity, reason in (
        ("inc-starved-capped",
         "context_complete is false; the caller module is not in the supplied context"),
        ("inc-vague-capped", "the rationale is not in the supplied context"),
    ):
        write_json(home / "work/reviews" / f"{identity}.result.json", dict(
            id=identity, merged=True, result=dict(review=dict(clear=False, response=dict(results=[
                dict(id="PATCH", verdict="unknown", reason=reason)])))))
    write_json(home / "work/reviews" / "inconclusive-reruns.json",
               {"attempts": {"inc-starved-capped": 3, "inc-vague-capped": 3},
                "unknown_streak": 0, "paused_until": 0.0})
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: 5_000.0, live_units={}, per_poll=10) == ["inc-starved-capped"]
    reopened = read_json(p.record_path(home, "inc-starved-capped"))
    assert reopened["review_rerun"]["attempt"] == 4
    assert reopened["review_rerun_builder"] == builder
    assert "review_rerun" not in read_json(p.record_path(home, "inc-vague-capped"))
    # Once the probe answers and the claim clears, this builder is skipped.
    reopened.pop("review_rerun", None)
    write_json(p.record_path(home, "inc-starved-capped"), reopened)
    assert p.schedule_inconclusive_reruns(
        home, clock=lambda: 5_001.0, live_units={}, per_poll=10) == []


def test_errored_inconclusive_rerun_is_counted_and_releases_the_claim(tree, monkeypatch):
    # Measured 2026-12-12: nine armed re-runs answered with the reviewer quota
    # error, merge_review recorded the error but left review_rerun set and the
    # ledger empty, so no pause ever engaged and the scan could not re-arm the
    # record. An error is an unknown answer to the same question.
    repo, home, old, sha = tree
    _inconclusive_record(home, "inc-err", sha, old, at=100.0,
                         rerun={"scheduled_at": 1.0, "attempt": 1})
    body = read_json(p.record_path(home, "inc-err"))
    body["review_pending"] = True
    write_json(p.record_path(home, "inc-err"), body)
    write_json(home / "work/reviews" / "inc-err.result.json", dict(
        id="inc-err", merged=False, result=dict(review_error="reviewer quota spent")))
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **kw: None)
    p.merge_reviews(home)
    record = read_json(p.record_path(home, "inc-err"))
    assert "review_rerun" not in record
    assert record["review_error"] == "reviewer quota spent"
    ledger = p._inconclusive_rerun_ledger(home)
    assert ledger["attempts"] == {"inc-err": 1} and ledger["unknown_streak"] == 1
    # A second errored re-run reaches the pause threshold. The record on disk
    # still carries the first error, but the pause reads the fresh refusal, so
    # its named reset extends the pause past the fixed day.
    body = read_json(p.record_path(home, "inc-err"))
    body["review_rerun"] = {"scheduled_at": 2.0, "attempt": 2}
    write_json(p.record_path(home, "inc-err"), body)
    reset = datetime(2026, 12, 23, 3, 0, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(p.time, "time",
                        lambda: datetime(2026, 12, 21, 4, 0, tzinfo=timezone.utc).timestamp())
    write_json(home / "work/reviews" / "inc-err.result.json", dict(
        id="inc-err", merged=False,
        result=dict(review_error="reviewer exited 1; resets Dec 23, 3am (UTC)")))
    p.merge_reviews(home)
    assert p._inconclusive_rerun_ledger(home)["paused_until"] == reset + p.REVIEW_QUOTA_RESET_GRACE_S


def test_suspicious_review_raises_the_fix_revert_obligation(tree,monkeypatch):
    from mishe_tauftauf import failure, intentions
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha)
    identity="suspicious"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,merged=False,result=dict(
        review=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="suspicious",
            reason="the probe reads the old pin",evidence=[])])))))
    sent=[]
    monkeypatch.setattr(failure,"default_notify",lambda home,role,text:sent.append((role,text)))
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="action-needed"
    entries=intentions.list_(home,"docs")
    assert [e["id"] for e in entries]==["review-"+sha[:12]]
    assert entries[0]["due"]>time.time()
    assert len(sent)==1 and identity in sent[0][1]


def test_a_failed_notice_cannot_lose_a_suspicious_finding(tree,monkeypatch):
    # Telling the owner ran before the record write, so a broken intentions
    # directory or an unavailable chat tape raised out of merge_reviews with the
    # verdict unwritten and review_pending still true (2026-11-18). The finding
    # is the durable fact; the notice is the secondary effect that may fail.
    from mishe_tauftauf import failure, intentions
    from mishe_tauftauf.feed import TapeUnknown
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha)
    identity="notice-failed"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    queued=home/"work/reviews"/f"{identity}.result.json"
    write_json(queued,dict(id=identity,merged=False,result=dict(
        review=dict(clear=False,response=dict(results=[dict(id="PATCH",verdict="suspicious",
            reason="the probe reads the old pin",evidence=[])])))))
    def unavailable(home,role,text): raise TapeUnknown("mishe-tape unavailable: no site home and no MISHE_TAPE_BIN")
    monkeypatch.setattr(failure,"default_notify",unavailable)
    p.merge_reviews(home)
    record=read_json(p.record_path(home,identity))
    assert record["review_state"]=="action-needed" and record["review_pending"] is False
    assert "mishe-tape unavailable" in record["review_notice_error"]
    assert [e["id"] for e in intentions.list_(home,"docs")]==["review-"+sha[:12]]
    assert read_json(queued)["merged"] is True


def test_spent_retry_ladder_raises_one_owner_obligation(tree,monkeypatch):
    # The eighth failed attempt spends the ladder: "exhausted" makes
    # _review_retry_lost answer False forever, so before this the record kept
    # review_pending true with no due, no unit, no intention and no message
    # (2026-11-17). The owner must get one obligation and one notice, and no
    # ninth unit; a re-scan of the spent record must add neither.
    from mishe_tauftauf import failure, intentions
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="spent"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        owner="docs",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),
        review_pending=True,review_error="reviewer quota spent"))
    for n in range(p.REVIEW_RETRY_MAX_ATTEMPTS):
        (home/"work/reviews"/f"{identity}-{n}.failed-attempt.json").parent.mkdir(parents=True,exist_ok=True)
        (home/"work/reviews"/f"{identity}-{n}.failed-attempt.json").write_text("{}")
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    sent=[]
    monkeypatch.setattr(failure,"default_notify",lambda home,role,text:sent.append((role,text)))
    current=read_json(p.record_path(home,identity))
    assert p.schedule_review_retry_if_needed(home,current) is False
    assert current["review_retry_state"]=="exhausted"
    assert "review_retry_due" not in current and not launched
    entries=intentions.list_(home,"docs")
    assert [e["id"] for e in entries]==["review-exhausted-"+sha[:12]]
    assert entries[0]["due"]>time.time()
    assert len(sent)==1 and sent[0][0]=="docs" and identity in sent[0][1]
    p.schedule_review_retry_if_needed(home,current)
    assert len(intentions.list_(home,"docs"))==1 and len(sent)==1 and not launched


def test_review_rematerialises_a_pruned_source_tree(tree,monkeypatch):
    # The disk-budget prune may reclaim a delivered release's worktree once its
    # review ladder is spent; a manual re-run of the review must then re-create
    # the exact committed tree from Git instead of failing with "reviewed tree
    # is missing" on every attempt (2026-12-01).
    repo,home,old,sha=tree
    # The live plant's site home sits inside the shared checkout (`.mishe-tauftauf`),
    # so the review path resolves the repository as the home's parent; mirror that
    # layout here so the inherited case exercises the real resolution.
    site=repo/"core"; site.mkdir(); home.rename(site); home=site
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="pruned-source"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        review_pending=True,review_retry_state="exhausted"))
    import shutil as _sh; _sh.rmtree(source)  # the prune removed the worktree
    seen={}
    def reviewer(home_arg,patch):
        seen["tree"]=patch["tree"];return dict(clear=True,response={})
    monkeypatch.setattr(p.wall_patch,"review",reviewer)
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    assert seen["tree"]==str(source) and Path(seen["tree"]).is_dir()
    assert read_json(p.record_path(home,identity))["review"]["clear"] is True


def test_review_rematerialises_a_pruned_previous_tree(tree,monkeypatch):
    # The disk-budget prune also reclaims the previous release worktree. With
    # it missing, every file became an unchanged entry carrying its full
    # after_text and the request for 15a8b159 reached 2,159,780 bytes (844,328
    # with the real before bytes), over the 1,750,000 review budget.
    repo,home,old,sha=tree
    site=repo/"core"; site.mkdir(); home.rename(site); home=site
    source=p.materialize(home,repo,sha);previous=p.materialize(home,repo,old)
    identity="pruned-previous"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass",code=0),
        review_pending=True,review_retry_state="exhausted"))
    import shutil as _sh; _sh.rmtree(previous)  # the prune removed the previous worktree
    seen={}
    def reviewer(home_arg,patch):
        seen["patch"]=patch;return dict(clear=True,response={})
    monkeypatch.setattr(p.wall_patch,"review",reviewer)
    monkeypatch.setattr(p,"config_paths",lambda *a:[])
    p.review(home,identity)
    entry=seen["patch"]["files"]["docs/page.md"]
    import base64
    assert entry["before"] is not None and entry["before"]!=entry["after"]
    assert base64.b64decode(entry["before"]["bytes"])==b"old"
    assert base64.b64decode(entry["after"]["bytes"]).startswith(b"new")


def test_retry_ladder_advances_on_each_failed_attempt(tree,monkeypatch):
    # Gating the retry on review_retry_state alone latched after the first
    # scheduling and left review_retry_delay's eight attempts unreachable: the
    # next failed attempt must raise the archive count and schedule the next rung.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="ladder"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    reviews=home/"work/reviews"
    write_json(reviews/f"{identity}.result.json",dict(id=identity,result=dict(review_error="quota spent"),merged=False))
    p.merge_reviews(home)
    assert read_json(p.record_path(home,identity))["review_retry_state"]=="scheduled in 1800s"
    # The scheduled retry ran, archived that failed attempt and failed again.
    (reviews/f"{identity}-1.failed-attempt.json").write_text("{}")
    write_json(reviews/f"{identity}.result.json",dict(id=identity,result=dict(review_error="quota spent"),merged=False))
    p.merge_reviews(home)
    assert read_json(p.record_path(home,identity))["review_retry_state"]=="scheduled in 3600s"
    retries=[argv for argv in launched if any("review-retry" in str(a) for a in argv)]
    deadlines=[next(a for a in argv if a.startswith("--on-calendar=")) for argv in retries]
    assert len(deadlines)==2 and deadlines[0]!=deadlines[1]
    for argv in retries:
        assert not any(a.startswith("--on-active=") for a in argv)


def test_quota_retry_waits_until_time_only_reset_plus_grace(tmp_path, monkeypatch):
    # A live Claude refusal says only "resets 4:50pm (UTC)". Fixed rungs can
    # wake before that window resets; retry once it has had a minute to recover.
    (tmp_path/"work/reviews").mkdir(parents=True)
    now = 1796486400.0  # 2026-12-05T16:00:00Z
    monkeypatch.setattr(p.time, "time", lambda: now)
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    current = dict(id="quota", sha="a"*40, review_pending=True,
                   review_error="patch reader failed: You've hit your 5-hour limit · resets 4:50pm (UTC)")
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert current["review_retry_due"] == 1796489460 + p._retry_spread("quota")  # 16:51:00Z + stagger


def test_a_far_future_retry_due_is_rearmed_instead_of_waiting_a_year(tmp_path, monkeypatch):
    # Measured 2026-12-16: 76 live calendars were armed for 2027-12-16 because
    # a stale "resets Dec 16, 3am (UTC)" advanced a year. The scan treats a due
    # beyond REVIEW_RETRY_DUE_MAX_S as lost and arms the ordinary rung.
    (tmp_path / "work/reviews").mkdir(parents=True)
    now = 1797405874.0
    monkeypatch.setattr(p.time, "time", lambda: now)
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    current = dict(id="stale", sha="c" * 40, review_pending=True,
                   review_retry_state="scheduled in 31535042s",
                   review_retry_due=now + 31535042,
                   review_error="reviewer exited 1; You've hit your weekly limit · "
                                "resets Dec 16, 3am (UTC)")
    assert p._review_retry_lost(current, now, live_units={"cccccccccccc": {"timers": ["t"]}},
                                timer_shas={"cccccccccccc"}, home=tmp_path) is True
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert len(armed) == 1 and armed[0] == now + p.REVIEW_RETRY_BASE_S + p._retry_spread("stale")


def test_oversize_review_error_probes_once_per_builder_and_blocks_unchanged(tmp_path, monkeypatch):
    # Measured 2026-12-14: 97373defe6f4 carried "complete review request
    # exceeds 1750000-byte budget ... split the release" with review_retry_state
    # "scheduled in 28800s": the ladder re-ran a request that can never fit.
    # Measured 2026-12-20: release 02b2645dcd06, blocked the same way, now fits
    # (1,671,760 bytes) after da1f59f65 shrank the builder. The lane records the
    # builder fingerprint, arms one delayed probe when the builder changed (or
    # a legacy record has none), and stays blocked while the builder matches.
    (tmp_path / "work/reviews").mkdir(parents=True)
    now = 1796486400.0
    monkeypatch.setattr(p.time, "time", lambda: now)
    monkeypatch.setattr(p, "review_request_builder_fingerprint", lambda: "builder-a")
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    oversize = ("complete review request exceeds 1750000-byte budget "
                "after optional context removal; split the release")
    current = dict(id="big", sha="a" * 40, review_pending=True,
                   review_retry_state="scheduled in 28800s", review_retry_due=1893456000.0,
                   review_error=oversize)
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert current["review_retry_state"] == "blocked: oversize"
    assert current["review_request_builder"] == "builder-a"
    assert len(armed) == 1
    assert armed[0] == now + p.REVIEW_OVERSIZE_PROBE_S + p._retry_spread("big")
    # The same refusal merged again while the probe is pending arms nothing.
    assert p.schedule_review_retry_if_needed(tmp_path, current) is False
    assert len(armed) == 1 and current["review_retry_due"] == armed[0]
    assert p._review_retry_lost(current, now, home=tmp_path) is False
    # The probe ran under the same builder and failed: its archive settles the
    # lane and drops the spent due; the scan must not resurrect it.
    (tmp_path / "work/reviews" / f"big-{int((now + 1) * 1e9)}.failed-attempt.json").write_text("{}")
    assert p.schedule_review_retry_if_needed(tmp_path, current) is False
    assert current["review_retry_state"] == "blocked: oversize"
    assert "review_retry_due" not in current
    assert p._review_retry_lost(current, now, home=tmp_path) is False
    # A changed builder makes the record re-probe once.
    monkeypatch.setattr(p, "review_request_builder_fingerprint", lambda: "builder-b")
    assert p._review_retry_lost(current, now, home=tmp_path) is True
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert current["review_request_builder"] == "builder-b"
    assert len(armed) == 2


def test_a_lost_oversize_probe_is_rearmed(tmp_path, monkeypatch):
    # An armed probe whose transient unit vanished past its due time is lost,
    # not a reason to stay blocked forever.
    (tmp_path / "work/reviews").mkdir(parents=True)
    now = 1796486400.0
    monkeypatch.setattr(p.time, "time", lambda: now)
    monkeypatch.setattr(p, "review_request_builder_fingerprint", lambda: "builder-a")
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    oversize = ("complete review request exceeds 1750000-byte budget "
                "after optional context removal; split the release")
    current = dict(id="lost-probe", sha="a" * 40, review_pending=True,
                   review_retry_state="blocked: oversize",
                   review_request_builder="builder-a",
                   review_ladder_since=now, review_retry_attempts=0,
                   review_retry_due=now - 3600, review_error=oversize)
    assert p._review_retry_lost(current, now, home=tmp_path) is True
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert len(armed) == 1


def test_a_stale_rung_before_the_oversize_lane_is_probed_once_not_hidden(tmp_path, monkeypatch):
    # Measured 2026-12-19: seven delivered records carried an oversize error,
    # a due time from 2026-12-16 and no live unit. The oversize exemption on
    # the error text alone answered "never lost", so the re-arm scan skipped
    # them and review_pending stayed true for good. A stale rung is lost and
    # re-armable; once the probe is armed for the current builder it is not.
    (tmp_path / "work/reviews").mkdir(parents=True)
    now = 1797679021.0
    monkeypatch.setattr(p.time, "time", lambda: now)
    monkeypatch.setattr(p, "review_request_builder_fingerprint", lambda: "builder-a")
    oversize = ("complete review request exceeds 1750000-byte budget "
                "after optional context removal; split the release")
    stale = dict(id="stale", sha="a" * 40, review_pending=True,
                 review_retry_state="scheduled in 274172s",
                 review_retry_due=now - 3600, review_error=oversize)
    assert p._review_retry_lost(stale, now, home=tmp_path) is True
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    assert p.schedule_review_retry_if_needed(tmp_path, stale) is True
    assert stale["review_retry_state"] == "blocked: oversize"
    assert stale["review_request_builder"] == "builder-a"
    assert len(armed) == 1
    assert p._review_retry_lost(stale, now, home=tmp_path) is False


def test_an_ordinary_review_error_still_arms_a_rung(tmp_path, monkeypatch):
    (tmp_path / "work/reviews").mkdir(parents=True)
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    current = dict(id="plain", sha="b" * 40, review_pending=True,
                   review_error="reviewer exited 1; connection reset")
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert len(armed) == 1


def test_a_spent_ladder_is_rearmed_once_its_quota_reset_has_passed(tmp_path, monkeypatch):
    # 2026-12-05: eight failed reviews spent the ladder while the session quota
    # refused every call (reset 16:50Z). The record stayed exhausted after the
    # reset. Before the reset it stays spent; after it, a fresh ladder starts and
    # counts only the failures from then on.
    reviews = tmp_path / "work/reviews"
    reviews.mkdir(parents=True)
    start = 1796486400  # 2026-12-05T16:00:00Z
    for n in range(p.REVIEW_RETRY_MAX_ATTEMPTS):
        ns = int((start + 60 * n) * 1e9)  # every failure before the 16:50Z reset
        (reviews / f"quota-{ns}.failed-attempt.json").write_text("{}")
    armed = []
    monkeypatch.setattr(p, "schedule_review_retry", lambda home, record, *, due, runner=None:
                        armed.append(due) or int(due))
    current = dict(id="quota", sha="a" * 40, review_pending=True, review_retry_state="exhausted",
                   review_retry_attempts=p.REVIEW_RETRY_MAX_ATTEMPTS,
                   review_error="patch reader failed: You've hit your 5-hour limit · resets 4:50pm (UTC)")
    monkeypatch.setattr(p.time, "time", lambda: start + 1800)  # 16:30Z, reset still ahead
    assert p.schedule_review_retry_if_needed(tmp_path, current) is False
    assert current["review_retry_state"] == "exhausted" and not armed
    monkeypatch.setattr(p.time, "time", lambda: start + 3600)  # 17:00Z, reset has passed
    assert p.schedule_review_retry_if_needed(tmp_path, current) is True
    assert current["review_ladder_since"] == start + 3600
    assert current["review_retry_attempts"] == 0
    assert armed == [start + 3600 + p.REVIEW_RETRY_BASE_S + p._retry_spread("quota")]


def test_retry_deadline_is_absolute_so_a_reload_cannot_postpone_it(tmp_path,monkeypatch):
    # A user-manager daemon-reload recomputes a transient --on-active timer
    # from the reload moment (measured 2026-11-17: sixteen pending retries due
    # 16:05-16:32 all moved to reload+delay and none fired). The unit must name
    # an absolute deadline instead, and the record must name the same one.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    current=dict(id="rel-1",sha="b"*40,source=str(tmp_path),review_pending=True)
    p.schedule_review_retry_if_needed(tmp_path,current)
    argv=launched[0]
    due=current["review_retry_due"]
    assert f"--on-calendar={p._calendar_time(due)}" in argv
    assert not any(a.startswith("--on-active=") for a in argv)
    assert due>int(time.time())+p.REVIEW_RETRY_BASE_S-2
    # A deadline already past never fires, so the armed time moves ahead; the
    # returned value is what the record must keep.
    armed=p.schedule_review_retry(tmp_path,current,due=time.time()-10)
    assert armed>=int(time.time())
    assert f"--on-calendar={p._calendar_time(armed)}" in launched[1]


def test_batched_retry_arming_spreads_deadlines_instead_of_herding(tmp_path, monkeypatch):
    # 2026-12-17 19:55:11Z: 72 retries were armed for the same second and 71
    # started within four seconds, stalling the root filesystem and tripping the
    # host containment guard. A batch armed in one scan must get distinct
    # deterministic deadlines spread over the stagger window.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    now=1797537600.0
    monkeypatch.setattr(p.time,"time",lambda:now)
    dues=[]
    for n in range(24):
        identity=f"batch-{n:02d}"
        current=dict(id=identity,sha=f"{n:040x}",review_pending=True)
        assert p.schedule_review_retry_if_needed(tmp_path,current) is True
        dues.append(current["review_retry_due"])
    assert len(set(dues)) >= 20, dues
    assert all(now + p.REVIEW_RETRY_BASE_S <= d <= now + p.REVIEW_RETRY_BASE_S + p.REVIEW_RETRY_SPREAD_S for d in dues)
    assert max(dues) - min(dues) > p.REVIEW_RETRY_SPREAD_S / 2, dues
    # Deterministic: the same identity always gets the same offset.
    assert p._retry_spread("batch-00") == p._retry_spread("batch-00")


def test_one_failed_attempt_schedules_one_retry(tmp_path,monkeypatch):
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    current=dict(id="rel-1",sha="a"*40,source=str(tmp_path),review_pending=True)
    p.schedule_review_retry_if_needed(tmp_path,current)
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==1 and current["review_retry_attempts"]==0
    (tmp_path/"work/reviews"/"rel-1-1.failed-attempt.json").write_text("{}")
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==2 and current["review_retry_attempts"]==1


def test_a_collected_retry_unit_is_armed_again(tmp_path,monkeypatch):
    # A transient calendar retry cannot be restarted after a stop/collect
    # (the root-migration flip stops every unit that names a moved tree). No
    # attempt is archived, so the attempt count alone cannot see the loss: the
    # recorded due time has to re-arm it, or the release stays review_pending.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    current=dict(id="rel-1",sha="a"*40,source=str(tmp_path),review_pending=True)
    p.schedule_review_retry_if_needed(tmp_path,current)
    due=current["review_retry_due"]
    assert len(launched)==1 and due > 0
    # Armed and not yet due: no duplicate unit.
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==1
    # The unit was stopped and collected: due long past, still no archive.
    current["review_retry_due"]=time.time() - p.REVIEW_RETRY_REARM_GRACE_S - 1
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==2
    assert current["review_retry_due"] > time.time()
    assert current["review_retry_state"]=="scheduled in 1800s"


def test_legacy_retry_without_a_recorded_due_time_is_armed_again(tmp_path,monkeypatch):
    # Live 2026-11-17: record 2c6380ae was armed before review_retry_due existed
    # (state "scheduled in 1800s", no archives, no due). The flip stops and
    # collects that transient unit, and the due-time check alone returned early
    # forever, so the review stayed stranded.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    current=dict(id="rel-1",sha="a"*40,source=str(tmp_path),review_pending=True,
                 review_retry_attempts=0,review_retry_state="scheduled in 1800s")
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==1 and current["review_retry_due"]>time.time()
    # Now that the due time is recorded, the next call leaves the unit alone.
    p.schedule_review_retry_if_needed(tmp_path,current)
    assert len(launched)==1


def test_scan_arms_a_legacy_review_that_failed_without_a_recorded_retry(tmp_path,monkeypatch):
    # Two delivered records carried a merged: true result with a reviewer error,
    # review_retry_attempts 0 and no retry state (2026-11-17). Nothing revisits a
    # merged record, so they stayed review_pending for good. A record that
    # already reported an error is not "a first review still running"; a fresh
    # record still is.
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=time.time()
    write_json(p.record_path(tmp_path,"rel-failed"),
               dict(id="rel-failed",sha="b"*40,source=str(tmp_path),phase="delivered",
                    review_pending=True,review_error="reviewer process failed"))
    write_json(tmp_path/"work/reviews"/"rel-failed-1.result.json",
               dict(id="rel-failed",result=dict(review_error="reviewer process failed"),merged=True))
    write_json(p.record_path(tmp_path,"rel-fresh"),
               dict(id="rel-fresh",sha="c"*40,source=str(tmp_path),phase="delivered",review_pending=True))
    assert p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units={})==["rel-failed"]
    assert len([c for c in calls if c[0]=="systemd-run"])==1
    record=read_json(p.record_path(tmp_path,"rel-failed"))
    assert record["review_retry_due"]>now and record["review_retry_attempts"]==0, record
    assert "review_retry_state" not in read_json(p.record_path(tmp_path,"rel-fresh"))


def test_scan_arms_a_first_review_whose_transient_unit_vanished(tmp_path, monkeypatch):
    # 2026-12-23 live: 8726520d1159 was delivered 2026-12-21 19:07Z and its first
    # review queue file stayed state=pending with no error and no retry rung, so
    # review-backlog named it stranded. The transient first-review unit can be
    # collected without writing a result; the scan re-arms an unarmed record once
    # its delivery is past REVIEW_FIRST_STRAND_S, leaves a fresh delivery alone,
    # and never duplicates a live first-review service.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(
        lambda argv,**kw: calls.append(argv) or type("R",(),{"stdout":"","returncode":0})()))
    now=1798015621.0
    old=now - p.REVIEW_FIRST_STRAND_S - 60
    for name,sha,delivered,phase in (("rel-strand","d"*40,old,"delivered"),("rel-fresh","e"*40,now-60,"delivered"),
                                     ("rel-running","f"*40,old,"delivered"),("rel-refused","9"*40,old,"check-failed")):
        write_json(p.record_path(tmp_path,name),
                   dict(id=name,sha=sha,source=str(tmp_path),phase=phase,
                        review_pending=True,delivered_at=delivered))
    live={"f"*12:{"timers":(),"services":(f"mishe-release-review-{'f'*12}-{'a'*12}.service",)}}
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units=live)
    assert armed==["rel-strand"], armed
    assert read_json(p.record_path(tmp_path,"rel-strand"))["review_retry_due"]>now
    assert "review_retry_state" not in read_json(p.record_path(tmp_path,"rel-fresh"))
    assert "review_retry_state" not in read_json(p.record_path(tmp_path,"rel-running"))
    # review() refuses a check-failed record, so arming it would only start a unit that
    # exits 2 -- and the scan would re-arm it every poll forever (2026-12-23: 136 of
    # 188 unique retry starts in two hours landed on such records).
    assert "review_retry_state" not in read_json(p.record_path(tmp_path,"rel-refused"))
    assert len([c for c in calls if c[0]=="systemd-run"])==1


def test_scan_retires_a_live_rung_for_a_record_review_refuses(tmp_path,monkeypatch):
    # The pre-fix scan armed 213 refused records with future due times (2026-12-23
    # 11:37Z, last due 13:13Z). Each timer would fire once, exit 2 without a model
    # call, and leave the due in the past. The scan now stops that timer and drops
    # the due; the record stays pending for the backlog but arms nothing until it
    # is delivered again.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=1798025600.0; sha="7"*40
    write_json(p.record_path(tmp_path,"rel-refused"),
               dict(id="rel-refused",sha=sha,source=str(tmp_path),phase="check-failed",
                    review_pending=True,review_retry_attempts=0,
                    review_retry_state="scheduled in 1800s",review_retry_due=now+600))
    timer=f"mishe-release-review-retry-{sha[:12]}-1798026200.timer"
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,
                                      live_units={sha[:12]:{"timers":(timer,),"services":()}})
    assert armed==[], armed
    assert [c for c in calls if c[0]=="systemctl"]==[["systemctl","--user","stop",timer]], calls
    assert not [c for c in calls if c[0]=="systemd-run"], calls
    record=read_json(p.record_path(tmp_path,"rel-refused"))
    assert "review_retry_due" not in record and record["review_pending"] is True


def test_work_poll_scan_rearms_only_a_lost_retry(tmp_path,monkeypatch):
    # A destroyed retry unit leaves no result, so merge_review never reaches the
    # record: work poll's scan is the deterministic detector. It must arm a
    # legacy and an overdue record, leave an armed one and a still-unreviewed
    # record alone, and re-arming must be idempotent within the same poll.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    launched=[]
    class NoUnits: stdout=""; returncode=0
    def fake(argv,**kw):
        if argv[0]=="systemd-run":
            launched.append(argv)
        return NoUnits()
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(fake))
    now=time.time()
    def record(identity, **extra):
        payload=dict(id=identity,sha=(identity*40)[:40],source=str(tmp_path),phase="delivered",review_pending=True)
        payload.update(extra)
        write_json(p.record_path(tmp_path,identity),payload)
    record("rel-legacy",review_retry_attempts=0,review_retry_state="scheduled in 1800s")
    record("rel-overdue",review_retry_attempts=0,review_retry_state="scheduled in 1800s",
           review_retry_due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1))
    record("rel-armed",review_retry_attempts=0,review_retry_state="scheduled in 1800s",
           review_retry_due=int(now+600))
    record("rel-fresh")
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units={})
    assert sorted(armed)==["rel-legacy","rel-overdue"], armed
    assert len(launched)==2, launched
    assert read_json(p.record_path(tmp_path,"rel-armed"))["review_retry_due"]==int(now+600)
    assert "review_retry_state" not in read_json(p.record_path(tmp_path,"rel-fresh"))
    assert p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units={})==[]
    assert len(launched)==2, launched


def test_scan_rearms_a_record_whose_merged_attempt_never_advanced_it(tmp_path,monkeypatch):
    # The record names the rung armed before its last failed attempt; that retry
    # then archived the attempt and re-ran the reviewer, and the merge wrote the
    # result but lost the record write. The attempt-count gate read the lag as "a
    # merge is pending" and stranded the release for good: five delivered records
    # on 2026-11-17 named attempts 0-1 against 1-2 archives, with no unit and a
    # due time hours past. A merged failed result is that lost rung; an unmerged
    # one still belongs to merge_review, which arms the next rung itself.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    launched=[]
    class NoUnits: stdout=""; returncode=0
    def fake(argv,**kw):
        if argv[0]=="systemd-run":
            launched.append(argv)
        return NoUnits()
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(fake))
    now=time.time()
    due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)
    for identity, merged in (("rel-merged",True),("rel-unmerged",False)):
        write_json(p.record_path(tmp_path,identity),
                   dict(id=identity,sha=(identity*4)[:40],source=str(tmp_path),phase="delivered",
                        review_pending=True,review_retry_attempts=0,
                        review_retry_state="scheduled in 1800s",review_retry_due=due))
        (tmp_path/"work/reviews"/f"{identity}-1.failed-attempt.json").write_text("{}")
        write_json(tmp_path/"work/reviews"/f"{identity}.result.json",
                   dict(id=identity,result=dict(review_error="reviewer quota spent"),merged=merged))
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units={})
    assert armed==["rel-merged"], armed
    repaired=read_json(p.record_path(tmp_path,"rel-merged"))
    assert repaired["review_retry_attempts"]==1
    assert repaired["review_retry_state"]=="scheduled in 3600s"
    assert repaired["review_retry_due"]>now
    assert len(launched)==1, launched
    assert read_json(p.record_path(tmp_path,"rel-unmerged"))["review_retry_due"]==due


def test_a_malformed_record_does_not_fail_the_work_poll(tmp_path,monkeypatch):
    # Review note on 3a2379dd: a record without "id" raised KeyError outside the
    # scan's caught tuple, so one bad write failed the whole work poll. The scan
    # skips what it cannot identify and still arms the rest.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    launched=[]
    class NoUnits: stdout=""; returncode=0
    def fake(argv,**kw):
        if argv[0]=="systemd-run":
            launched.append(argv)
        return NoUnits()
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(fake))
    now=time.time()
    write_json(p.record_path(tmp_path,"rel-good"),
               dict(id="rel-good",sha="9"*40,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 1800s"))
    write_json(p.record_path(tmp_path,"rel-noid"),
               dict(sha="8"*40,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 1800s"))
    write_json(p.record_path(tmp_path,"rel-empty-id"),
               dict(id="",sha="7"*40,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 1800s"))
    assert p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units={})==["rel-good"]
    assert len(launched)==1, launched
    assert read_json(p.record_path(tmp_path,"rel-noid"))["review_retry_state"]=="scheduled in 1800s"


def test_a_record_with_a_live_retry_unit_is_not_armed_again(tmp_path,monkeypatch):
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/releases").mkdir(parents=True)
    (tmp_path/"work/reviews").mkdir(parents=True)
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:launched.append(argv)))
    now=time.time()
    legacy_sha,overdue_sha="2"*40,"3"*40
    write_json(p.record_path(tmp_path,"rel-legacy"),
               dict(id="rel-legacy",sha=legacy_sha,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 1800s"))
    write_json(p.record_path(tmp_path,"rel-overdue"),
               dict(id="rel-overdue",sha=overdue_sha,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 1800s",
                    review_retry_due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)))
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,
                                      live_units={legacy_sha[:12]:
                                                  {"timers": (f"mishe-release-review-retry-{legacy_sha[:12]}-1794930448.timer",),
                                                   "services": ()}})
    assert armed==["rel-overdue"], armed
    assert len(launched)==1, launched
    # Once the overdue rung is armed, its record names a fresh deadline and the
    # next poll leaves both records alone even though both units are live.
    assert p.rearm_lost_review_retries(
        tmp_path,clock=lambda: now,
        live_units={legacy_sha[:12]:{"timers": (f"mishe-release-review-retry-{legacy_sha[:12]}-1794930448.timer",), "services": ()},
                    overdue_sha[:12]:{"timers": (f"mishe-release-review-retry-{overdue_sha[:12]}-1794930449.timer",), "services": ()}})==[]
    assert len(launched)==1, launched


def test_a_timer_postponed_past_its_deadline_is_replaced(tmp_path,monkeypatch):
    # A user-manager daemon-reload recomputes a monotonic timer's base from the
    # reload, so a pending retry can outlive the deadline its record names
    # (2026-11-17: sixteen retries due 16:05-16:32 all moved to reload+delay and
    # none fired). A live timer this far past its recorded deadline is stopped
    # and re-armed; a review running now is a service, not a timer, and is never
    # duplicated.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=time.time()
    stale,running,spent="4"*40,"5"*40,"6"*40
    for name,sha,attempts in (("rel-stale",stale,0),("rel-running",running,0),
                              ("rel-spent",spent,p.REVIEW_RETRY_MAX_ATTEMPTS)):
        write_json(p.record_path(tmp_path,name),
                   dict(id=name,sha=sha,source=str(tmp_path),phase="delivered",review_pending=True,
                        review_retry_attempts=attempts,review_retry_state="scheduled in 7200s",
                        review_retry_due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)))
    for attempt in range(p.REVIEW_RETRY_MAX_ATTEMPTS):
        (tmp_path/"work/reviews"/f"rel-spent-{attempt}.failed-attempt.json").write_text("{}")
    stale_timer=f"mishe-release-review-retry-{stale[:12]}-1794930448.timer"
    spent_timer=f"mishe-release-review-retry-{spent[:12]}-1794930448.timer"
    live={stale[:12]:{"timers": (stale_timer,), "services": ()},
          running[:12]:{"timers": (),
                        "services": (f"mishe-release-review-retry-{running[:12]}-1794930448.service",)},
          spent[:12]:{"timers": (spent_timer,), "services": ()}}
    armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units=live)
    assert sorted(armed)==["rel-spent","rel-stale"], armed
    stops=[c for c in calls if c[0]=="systemctl" and "stop" in c]
    # The spent ladder gets no replacement, so its pending unit is left to run
    # its one review rather than be stopped with nothing to take its place.
    assert stops==[["systemctl","--user","stop",stale_timer]], stops
    runs=[c for c in calls if c[0]=="systemd-run"]
    assert len(runs)==1 and any(a.startswith("--on-calendar=") for a in runs[0]), runs
    assert read_json(p.record_path(tmp_path,"rel-spent"))["review_retry_state"]=="exhausted"
    assert read_json(p.record_path(tmp_path,"rel-running"))["review_retry_due"]==int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)


def test_a_failed_rearm_leaves_the_postponed_timer_running(tmp_path,monkeypatch):
    # A start that fails arms nothing, so the old timer is the only pending
    # attempt. Stopping it would leave review_pending true with no unit at all:
    # the next poll can only try the same failing start again. The recorded due
    # time is kept, so that poll does retry the arming.
    from mishe_tauftauf import release_promotion as p
    (tmp_path/"work/reviews").mkdir(parents=True)
    (tmp_path/"work/releases").mkdir(parents=True)
    calls=[]
    def run(argv,**kw):
        calls.append(argv)
        if argv[0]=="systemd-run":
            raise subprocess.CalledProcessError(1,argv)
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(run))
    now=time.time(); sha="4"*40
    stale_due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)
    write_json(p.record_path(tmp_path,"rel-stale"),
               dict(id="rel-stale",sha=sha,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 7200s",
                    review_retry_due=stale_due))
    timer=f"mishe-release-review-retry-{sha[:12]}-1794930448.timer"
    p.rearm_lost_review_retries(tmp_path,clock=lambda: now,
                                live_units={sha[:12]:{"timers":(timer,),"services":()}})
    assert not [c for c in calls if c[0]=="systemctl" and "stop" in c], calls
    record=read_json(p.record_path(tmp_path,"rel-stale"))
    assert record["review_retry_state"].startswith("scheduling failed:"), record
    assert record["review_retry_due"]==stale_due and record["review_pending"] is True


def _overdue_retry(tmp_path, now, sha="a"*40, identity="rel-overdue"):
    (tmp_path/"work/reviews").mkdir(parents=True, exist_ok=True)
    (tmp_path/"work/releases").mkdir(parents=True, exist_ok=True)
    write_json(p.record_path(tmp_path,identity),
               dict(id=identity,sha=sha,source=str(tmp_path),phase="delivered",review_pending=True,
                    review_retry_attempts=0,review_retry_state="scheduled in 7200s",
                    review_retry_due=int(now-p.REVIEW_RETRY_REARM_GRACE_S-1)))
    return f"mishe-release-review-retry-{sha[:12]}-1794930448.timer"


def test_rearm_scan_runs_while_a_wake_holds_the_quiet_lock(tmp_path,monkeypatch):
    # A wake runner holds .dispatch.lock SHARED for its whole run (core.supervisor:
    # delivery waits for every running wake to end), so an exclusive re-arm scan is
    # refused exactly while any role is awake. Measured 2026-11-17 with three wakes
    # up: all sixteen overdue records hit DeliveryBusy and no retry was re-armed.
    # The scan must exclude the exclusive writers only, so a shared hold runs it.
    import fcntl
    (tmp_path/"dispatch").mkdir()
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=time.time(); timer=_overdue_retry(tmp_path,now)
    quiet=(tmp_path/"dispatch/.dispatch.lock").open("a+")
    fcntl.flock(quiet.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,
            live_units={("a"*12):{"timers":(timer,),"services":()}},skipped=[])
    finally:
        quiet.close()
    assert armed==["rel-overdue"], armed
    runs=[c for c in calls if c[0]=="systemd-run"]
    assert len(runs)==1 and any(a.startswith("--on-calendar=") for a in runs[0]), runs
    # The superseded monotonic timer is stopped only after the replacement is armed.
    assert [c for c in calls if c[0]=="systemctl"]==[["systemctl","--user","stop",timer]]


def test_rearm_scan_counts_records_an_exclusive_holder_blocks(tmp_path,monkeypatch):
    # A delivery or activation holds the same lock exclusively. The record cannot be
    # read-modified-written then, so the scan skips it and reports that skip instead
    # of leaving a starved retry looking like nothing was overdue.
    import fcntl
    (tmp_path/"dispatch").mkdir()
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=time.time(); timer=_overdue_retry(tmp_path,now)
    quiet=(tmp_path/"dispatch/.dispatch.lock").open("a+")
    fcntl.flock(quiet.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    skipped=[]
    try:
        armed=p.rearm_lost_review_retries(tmp_path,clock=lambda: now,
            live_units={("a"*12):{"timers":(timer,),"services":()}},skipped=skipped)
    finally:
        quiet.close()
    assert armed==[] and skipped==["rel-overdue"], (armed,skipped)
    assert calls==[] and read_json(p.record_path(tmp_path,"rel-overdue"))["review_pending"] is True


def test_a_held_scan_lock_skips_the_poll_instead_of_arming_twice(tmp_path,monkeypatch):
    # Two polls must not arm two units for the same rung. The records lock that
    # serialises scans also makes the late one a no-op; the next poll then sees
    # the fresh deadline.
    import fcntl
    calls=[]
    monkeypatch.setattr(p.subprocess,"run",_delegate_non_systemd(lambda argv,**kw:calls.append(argv)))
    now=time.time(); timer=_overdue_retry(tmp_path,now)
    live={("a"*12):{"timers":(timer,),"services":()}}
    scan=(tmp_path/"work/.review-records.lock").open("a+")
    fcntl.flock(scan.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units=live)==[]
    finally:
        scan.close()
    assert [c for c in calls if c[0]=="systemd-run"]==[]
    assert p.rearm_lost_review_retries(tmp_path,clock=lambda: now,live_units=live)==["rel-overdue"]
    assert len([c for c in calls if c[0]=="systemd-run"])==1


def test_retry_over_an_unmerged_failure_reruns_the_review(tree,monkeypatch):
    # The scheduled retry must re-run the model even when a wake deferred the first
    # failure's merge. Merely merging it would record the error and return without
    # a second attempt, wasting the retry.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    identity="retry-unmerged"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",source=str(source),paths=["docs/page.md"],check=dict(output="pass"),review_pending=True))
    write_json(home/"work/reviews"/f"{identity}.result.json",dict(id=identity,result=dict(review_error="reviewer quota spent"),merged=False))
    calls=[]
    monkeypatch.setattr(p.wall_patch,"review",lambda *a,**k:calls.append(1) or dict(clear=True))
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:None)
    assert p.review(home,identity)["phase"]=="reviewed"
    assert len(calls)==1
    assert list((home/"work/reviews").glob("*.failed-attempt.json"))


def test_review_retry_delay_backs_off_and_gives_up(tmp_path):
    from mishe_tauftauf import release_promotion as p
    reviews=tmp_path/"work/reviews";reviews.mkdir(parents=True)
    delays=[]
    for attempt in range(p.REVIEW_RETRY_MAX_ATTEMPTS):
        delays.append(p.review_retry_delay(tmp_path,"rel-1"))
        (reviews/f"rel-1-{attempt}.failed-attempt.json").write_text("{}")
    assert delays==[1800,3600,7200,14400,28800,28800,28800,28800]
    assert p.review_retry_delay(tmp_path,"rel-1") is None
    # Another release's archives do not count against this one.
    assert p.review_retry_delay(tmp_path,"rel-2")==1800


def test_config_inventory_excludes_host_guards_and_other_sites(tmp_path):
    from mishe_tauftauf.release_boundary import owned_runtime_units
    from mishe_tauftauf.units import MARKER
    h=tmp_path/"owned";unitdir=tmp_path/"units";unitdir.mkdir()
    (unitdir/"mishe-host-guard.service").write_text("protected host service")
    (unitdir/"mishe-other.service").write_text(MARKER+"\nEnvironment=MISHE_SEED_HOME=/other/plant\n")
    (unitdir/"mishe-owned.service").write_text(MARKER+f"\nEnvironment=MISHE_SEED_HOME={h}\n")
    (unitdir/"mishe-owned.timer").write_text(MARKER+"\nUnit=mishe-owned.service\n")
    assert {p.name for p in owned_runtime_units(h,unitdir)}=={"mishe-owned.service","mishe-owned.timer"}


def test_config_inventory_uses_bound_prefix_not_mishe(tmp_path):
    # Tgft's pin froze because activation always synced prefix "mishe" and inventoried
    # only mishe-* units: a tgft promotion would rewrite the main plant. The bound
    # prefix (plant.json, else the live registry) names this site's units instead.
    from mishe_tauftauf.release_boundary import owned_runtime_units
    from mishe_tauftauf.state_files import write_json
    h = tmp_path / "site"; h.mkdir(); unitdir = tmp_path / "units"; unitdir.mkdir()
    write_json(h / "plant.json", {"prefix": "tgft"})
    tgft_marker = "# tgft-generated: observation runtime (edit nothing here; run `mishe sync`)"
    (unitdir / "tgft-wake@trainer.service").write_text(tgft_marker + f"\nEnvironment=MISHE_SEED_HOME={h}\n")
    (unitdir / "tgft-other.service").write_text(tgft_marker + "\nEnvironment=MISHE_SEED_HOME=/other/plant\n")
    (unitdir / "mishe-owned.service").write_text("# mishe-generated: observation runtime\n"
                                                  f"Environment=MISHE_SEED_HOME={h}\n")
    assert {p.name for p in owned_runtime_units(h, unitdir)} == {"tgft-wake@trainer.service"}


def test_inbound_relay_activation_rollback_and_reapply_preserve_the_legacy_timer(tree, monkeypatch):
    from mishe_tauftauf import runtime_cli, units
    from mishe_tauftauf.release_boundary import owned_runtime_units

    repo, home, old, _ = tree
    (repo / "duties.json").write_text('{"duties": []}')
    (repo / "checks").mkdir()
    script = "checks/human-inbound-relayed.py"
    (repo / script).write_text("print('released relay')\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "release the inbound relay")
    sha = git(repo, "rev-parse", "HEAD")
    (repo / script).write_text("print('checkout relay')\n")
    old_source = p.materialize(home, repo, old)
    p.point(home, old_source)
    (home / "bin").mkdir()
    unit_dir = home / "unit-fixture"
    unit_dir.mkdir()
    service = unit_dir / "mishe-human-inbound-relay.service"
    timer = unit_dir / "mishe-human-inbound-relay.timer"
    original_service = (f"[Service]\nType=oneshot\nEnvironment=MISHE_SEED_HOME={home}\n"
                        f"ExecStart={sys.executable} -I {repo / script} --home {home} --relay\n")
    original_timer = f"[Timer]\nOnUnitActiveSec=300\nUnit={service.name}\n"
    service.write_text(original_service)
    timer.write_text(original_timer)
    assert owned_runtime_units(home.parent / "different-plant", unit_dir) == []

    monkeypatch.setattr(p, "config_paths", lambda site: owned_runtime_units(site, unit_dir))
    monkeypatch.setattr(p, "reload_units", lambda: None)
    monkeypatch.setattr(runtime_cli, "default_pythonpath", lambda: str(p.current_link(home) / "src"))
    monkeypatch.setattr(p.boundary, "invoke_arm_consumer", lambda *args: {"result": "success"})
    duty = units.Producer(name="human-inbound-relayed", command=["/bin/true"], every_seconds=120)

    def sync(args, site, now):
        cfg = units.Config(site, repo, sys.executable, args.pythonpath, unit_dir)
        # Isolate the two relay files; other runtime units are exercised separately.
        files = units.render(cfg, [], producers=[duty])
        for path in (service, timer):
            path.write_text(files[path.name])

    monkeypatch.setattr(runtime_cli, "run_units", sync)
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[:2] == ["systemctl", "--user"]:
            if "is-enabled" in argv:  # read-only probe, never a state change
                return subprocess.CompletedProcess(argv, 1)
            pytest.fail(f"existing inbound timer enablement was changed: {argv}")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    calls = []

    def probe(argv, *, cwd, **kwargs):
        import shlex

        assert p.current_link(home).resolve() == cwd
        command = next(line.removeprefix("ExecStart=") for line in service.read_text().splitlines()
                       if line.startswith("ExecStart="))
        output = subprocess.check_output(shlex.split(command), text=True).strip()
        calls.append(output)
        if cwd == old_source:
            assert service.read_text() == original_service
            assert timer.read_text() == original_timer
        return {"code": int(len(calls) == 1), "output": output}

    def promote():
        return p.promote(home, repo, sha, previous=old, check=[sys.executable, "-c", "pass"],
                         observe=["probe"], probe=probe, reviewer=lambda *args: None,
                         closure=lambda *args: None)

    assert promote()["phase"] == "rolled-back"
    assert promote()["phase"] == "delivered"
    assert calls == ["released relay", "checkout relay", "released relay"]


@pytest.mark.parametrize("prior_phase", ["reverted", "reverting", "UNKNOWN"])
def test_reapply_same_sha_reuses_independent_review_for_new_delivery(tree,monkeypatch,prior_phase):
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha);p.materialize(home,repo,old)
    for identity,phase in (("first",prior_phase),("second","delivered")):
        write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase=phase,source=str(source),
            paths=["docs/page.md"],check=dict(output="pass"),observed=True,review_pending=True))
    launched=[]
    monkeypatch.setattr(p.subprocess,"run",lambda argv,**kw:launched.append(argv))
    p.enqueue_review(home,read_json(p.record_path(home,"first")))
    p.enqueue_review(home,read_json(p.record_path(home,"second")))
    calls=[]
    monkeypatch.setattr(p.wall_patch,"review",lambda *a:calls.append(1) or dict(clear=True))
    p.review(home,"first")
    p.merge_reviews(home)
    launches=[argv for argv in launched if any("release-review" in str(a) for a in argv)]
    assert len(launches)==1 and len(calls)==1
    assert read_json(p.record_path(home,"second"))["review_pending"] is False
    assert read_json(p.record_path(home,"first"))["phase"]==prior_phase


def test_review_merge_retries_a_transient_wake_lock(tree, monkeypatch):
    from contextlib import contextmanager
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="retry-merge"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",review_pending=True))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    attempts=[]
    @contextmanager
    def flaky_lock(h, **kw):
        attempts.append(1)
        if len(attempts)<3: raise p.DeliveryBusy("running wake holds dispatch lock")
        yield
    monkeypatch.setattr(p,"delivery_lock",flaky_lock)
    now=[0.0]
    p.merge_review(home,queued,sleep=lambda s:now.__setitem__(0,now[0]+s),clock=lambda:now[0],retry_s=2.0)
    assert len(attempts)==3
    assert read_json(queued)["merged"] is True and "merge_error" not in read_json(queued)
    record=read_json(p.record_path(home,identity))
    assert record["review_pending"] is False and record["review_state"]=="clear"


def test_review_merge_runs_while_a_wake_holds_the_quiet_lock(tree, monkeypatch):
    # A wake runner holds .dispatch.lock SHARED for its whole run. The merge only
    # needs to exclude delivery/activation, so it joins the shared hold; an
    # exclusive merge was refused exactly while any role was awake (measured
    # 2026-11-17: seventy queued results carried merge_error for that reason).
    import fcntl
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="wake-merge"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",review_pending=True))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    (home/"dispatch").mkdir(exist_ok=True)
    quiet=(home/"dispatch/.dispatch.lock").open("a+")
    fcntl.flock(quiet.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        now=[0.0]
        p.merge_review(home,queued,sleep=lambda s:now.__setitem__(0,now[0]+s),clock=lambda:now[0],retry_s=2.0)
    finally:
        quiet.close()
    assert read_json(queued)["merged"] is True and "merge_error" not in read_json(queued)
    record=read_json(p.record_path(home,identity))
    assert record["review_pending"] is False and record["review_state"]=="clear"

def test_a_merged_verdict_clears_the_earlier_review_error(tree, monkeypatch):
    # A record kept its last review_error text after a good verdict merged, so a
    # reviewed release read as failed, and the oversize/payment classifiers act
    # on that text. The verdict answers the question the error failed to.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="err-then-clear"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",
        review_pending=True,review_error="reviewer quota spent"))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    now=[0.0]
    p.merge_review(home,queued,sleep=lambda s:now.__setitem__(0,now[0]+s),clock=lambda:now[0],retry_s=2.0)
    record=read_json(p.record_path(home,identity))
    assert record["review_pending"] is False and record["review_state"]=="clear"
    assert "review_error" not in record


def test_a_merged_verdict_clears_and_stops_the_retry_rung(tree, monkeypatch):
    # An error's retry rung armed before a verdict merged stayed on the record
    # as a past review_retry_due, and its pending timer fired a unit that
    # review() immediately returned from (measured 2026-12-23: 434 reviewed
    # records carried a stale due). The verdict makes the rung moot.
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="err-then-clear-rung"
    timer=f"mishe-release-review-retry-{sha[:12]}-123.timer"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",
        review_pending=True,review_error="reviewer quota spent",
        review_retry_state="scheduled in 1800s",review_retry_due=123.0))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    stopped=[]
    monkeypatch.setattr(p.units,"live_review_retry_units",
        lambda prefix=None: {sha[:12]: {"timers": (timer,), "services": ()}})
    monkeypatch.setattr(p,"_stop_timers",lambda names: stopped.extend(names))
    now=[0.0]
    p.merge_review(home,queued,sleep=lambda s:now.__setitem__(0,now[0]+s),clock=lambda:now[0],retry_s=2.0)
    record=read_json(p.record_path(home,identity))
    assert record["review_pending"] is False and record["review_state"]=="clear"
    assert "review_retry_due" not in record and "review_retry_state" not in record
    assert stopped==[timer]


def test_review_merge_defers_to_a_scan_then_merges(tree, monkeypatch):
    # The merge and the re-arm scan read-modify-write the same records, so one
    # must not overwrite the other. The shared dispatch lock cannot order them
    # (wakes hold it shared too); the records lock does, and a busy one is a
    # retry rather than a lost result.
    import fcntl
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="scan-merge"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",review_pending=True))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    held=(home/"work/.review-records.lock").open("a+")
    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    now=[0.0]; released=[]
    def sleep(s):
        now[0]+=s
        if not released:
            fcntl.flock(held.fileno(), fcntl.LOCK_UN); released.append(1)
    try:
        p.merge_review(home,queued,sleep=sleep,clock=lambda:now[0],retry_s=5.0)
    finally:
        held.close()
    assert released==[1] and now[0]>0
    assert read_json(queued)["merged"] is True
    assert read_json(p.record_path(home,identity))["review_pending"] is False


def test_review_merge_keeps_pending_evidence_when_lock_never_frees(tree, monkeypatch):
    from contextlib import contextmanager
    repo,home,old,sha=tree
    source=p.materialize(home,repo,sha); p.materialize(home,repo,old)
    identity="busy-merge"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        source=str(source),paths=["docs/page.md"],check=dict(output="pass"),owner="genome",review_pending=True))
    queued=home/"work/reviews"/f"{identity}.result.json"
    queued.parent.mkdir(parents=True,exist_ok=True)
    write_json(queued,dict(id=identity,result=dict(review=dict(clear=True)),merged=False))
    attempts=[]
    @contextmanager
    def always_busy(h, **kw):
        attempts.append(1)
        raise p.DeliveryBusy("running wake holds dispatch lock")
        yield
    monkeypatch.setattr(p,"delivery_lock",always_busy)
    now=[0.0]
    p.merge_review(home,queued,sleep=lambda s:now.__setitem__(0,now[0]+s),clock=lambda:now[0],retry_s=1.0)
    assert len(attempts)>=2
    result=read_json(queued)
    assert result["merged"] is False and "dispatch lock" in result["merge_error"]
    assert read_json(p.record_path(home,identity))["review_pending"] is True


def test_review_merge_batch_budget_bounds_work_poll_time(tree, monkeypatch):
    from contextlib import contextmanager
    repo, home, old, sha = tree
    source = p.materialize(home, repo, sha); p.materialize(home, repo, old)
    for i in range(4):
        identity = f"batch-{i}"
        write_json(p.record_path(home, identity), dict(id=identity, sha=sha, previous=old, phase="delivered",
            source=str(source), paths=["docs/page.md"], check=dict(output="pass"), owner="genome", review_pending=True))
        queued = home/"work/reviews"/f"{identity}.result.json"
        queued.parent.mkdir(parents=True, exist_ok=True)
        write_json(queued, dict(id=identity, result=dict(review=dict(clear=True)), merged=False))
    attempts = []
    @contextmanager
    def always_busy(h, **kw):
        attempts.append(1)
        raise p.DeliveryBusy("running wake holds dispatch lock")
        yield
    monkeypatch.setattr(p, "delivery_lock", always_busy)
    now = [0.0]
    p.merge_reviews(home, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0], budget_s=20.0)
    assert now[0] <= 20.5          # one bounded batch, not 4 x 30s
    assert len(attempts) >= 4      # every pending result still attempted
    for i in range(4):
        result = read_json(home/"work/reviews"/f"batch-{i}.result.json")
        assert result["merged"] is False and "dispatch lock" in result["merge_error"]


def test_activation_starts_new_owned_timer_without_enabling_old_triggers(tree,monkeypatch):
    from mishe_tauftauf import runtime_cli
    repo,home,old,sha=tree
    (home/"bin").mkdir()
    existing=home/"mishe-existing.timer";existing.write_text("existing")
    new=home/"mishe-new.timer"
    monkeypatch.setattr(p,"config_paths",lambda h:[x for x in (existing,new) if x.exists()])
    monkeypatch.setattr(runtime_cli,"run_units",lambda *a:new.write_text("new"))
    calls=[];real_run=p.subprocess.run
    def record_systemctl(argv,**kw):
        if argv[0]=="git": return real_run(argv,**kw)      # the pin mirror still reads git HEAD
        calls.append(argv)
    monkeypatch.setattr(p.subprocess,"run",record_systemctl)
    p.activate(home,repo,repo,sha)
    assert ["systemctl","--user","enable","--now","mishe-new.timer"] in calls
    assert not any("mishe-existing.timer" in call and "enable" in call and "is-enabled" not in call for call in calls)


def test_review_binding_rejects_different_committed_release_tree(tree):
    repo,home,old,sha=tree
    new=p.materialize(home,repo,sha);before=p.materialize(home,repo,old)
    reviewed=dict(files={"docs/page.md":dict(after=p.wall_patch.snapshot(new/"docs/page.md"))})
    p.bind_reviewed_source(new,reviewed)
    with pytest.raises(ValueError,match="reviewed bytes"):
        p.bind_reviewed_source(before,reviewed)


def test_generated_resolver_configuration_is_restored(tree,monkeypatch):
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree
    resolver=home/"resolvers.generated.json";write_json(resolver,{"old.service":"health"})
    before={str(path):p.wall_patch.snapshot(path) for path in p.config_paths(home)}
    write_json(resolver,{"new.service":"genome"})
    monkeypatch.setattr(p,"reload_units",lambda:None)
    p.restore_configuration(home,before)
    assert read_json(resolver)=={"old.service":"health"}


def test_revert_refuses_later_same_site_configuration_without_deleting_it(tree,monkeypatch):
    from mishe_tauftauf.state_files import write_json
    repo,home,old,sha=tree
    original=home/"original.service";original.write_text("delivered")
    later=home/"later.service";later.write_text("peer work")
    timer=home/"later.timer";timer.write_text("peer timer")
    identity="later-peer"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,phase="delivered",
        config_after={str(original):p.wall_patch.snapshot(original)},config_before={},observe_argv=["probe"]))
    monkeypatch.setattr(p,"config_paths",lambda *a:[original,later,timer])
    with pytest.raises(ValueError,match="configuration inventory changed"):
        p.revert(home,identity)
    assert later.read_text()=="peer work" and timer.read_text()=="peer timer" and original.read_text()=="delivered"


def test_failed_explicit_revert_remains_unknown_in_checkpoint_metrics(tree,monkeypatch):
    from mishe_tauftauf.state_files import write_json
    from mishe_tauftauf import work_metrics
    repo,home,old,sha=tree;p.materialize(home,repo,old)
    identity="failed-revert"
    write_json(p.record_path(home,identity),dict(id=identity,sha=sha,previous=old,created_at=1,delivered_at=10,
        phase="delivered",observed=True,config_before={},config_after={},observe_argv=["probe"]))
    monkeypatch.setattr(p,"config_paths",lambda *a:[]);monkeypatch.setattr(p,"reload_units",lambda:None)
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a:dict(result="success"))
    monkeypatch.setattr(p,"run",lambda *a,**kw:dict(code=1,output="restored probe failed"))
    monkeypatch.setattr(p.time,"time",lambda:100)
    assert p.revert(home,identity)["phase"]=="UNKNOWN"
    write_json(home/"work/experiment/manifest.json",dict(version=1,start=0,end=86400,recovery_events_version=1))
    facts=work_metrics.report(home,start=0,end=200)["reverts_rework"]
    assert facts["explicit_reverts"]==0 and facts["failed_recoveries"]==1 and facts["coverage"]=="UNKNOWN"


def test_review_binding_uses_git_executable_mode_with_mixed_checkout_permissions(tree):
    repo,home,old,sha=tree
    page=repo/"docs/page.md"; page.chmod(0o600)
    reviewed=dict(files={"docs/page.md":dict(after=p.wall_patch.snapshot(page))})
    source=p.materialize(home,repo,sha)
    (source/"docs/page.md").chmod(0o664)
    p.bind_reviewed_source(source,reviewed)
    (source/"docs/page.md").chmod(0o775)
    with pytest.raises(ValueError,match="reviewed bytes"):
        p.bind_reviewed_source(source,reviewed)


def _release(path, text):
    path.mkdir()
    git(path, "init", "-q"); git(path, "config", "user.name", "test"); git(path, "config", "user.email", "t@example.org")
    (path/"f.txt").write_text(text); git(path, "add", "."); git(path, "commit", "-qm", text)
    return git(path, "rev-parse", "HEAD")


def test_point_flips_the_stable_runtime_path_atomically(tmp_path):
    a=tmp_path/"rel-a";b=tmp_path/"rel-b";home=tmp_path/"home";home.mkdir()
    sha_a=_release(a,"a"); sha_b=_release(b,"b")
    p.point(home,a)
    assert p.current_link(home).resolve()==a.resolve()
    p.point(home,b)                                   # replaces the existing link
    assert p.current_link(home).resolve()==b.resolve()
    assert p.current_link(home).is_symlink()
    assert not [x for x in (home/"runtime").iterdir() if x.name!="current"]   # no temp link left behind


def test_point_mirrors_the_pin_record_to_the_pointed_release(tmp_path):
    a=tmp_path/"rel-a";b=tmp_path/"rel-b";home=tmp_path/"home";home.mkdir()
    sha_a=_release(a,"a"); sha_b=_release(b,"b")
    p.point(home,a)
    record=read_json(home/"health"/"runtime-release.json")
    assert record["sha"]==sha_a and record["source"]==str(a.resolve()) and record["version"]==1
    p.point(home,b)                                   # advance and rollback are the same move
    record=read_json(home/"health"/"runtime-release.json")
    assert record["sha"]==sha_b and record["source"]==str(b.resolve())
    p.point(home,a)
    assert read_json(home/"health"/"runtime-release.json")["sha"]==sha_a


def test_default_activation_generates_units_and_wrapper_on_the_stable_path_not_a_sha(tree,monkeypatch):
    # 2026-11-05: five consumers carried four different pinned shas, doctor logged drift 114 times, and moving the pin
    # was a multi-hour reviewed ritual. Units and the wrapper now name runtime/current only.
    from mishe_tauftauf import runtime_cli
    repo,home,old,sha=tree
    (home/"bin").mkdir()
    seen=[]
    monkeypatch.setattr(p,"config_paths",lambda h:[])
    monkeypatch.setattr(runtime_cli,"run_units",lambda args,*a:seen.append(args.pythonpath))
    p.activate(home,repo,repo,sha)
    stable=str(p.current_link(home)/"src")
    assert seen==[stable]
    for name in ("mishe","mishe-tauftauf"):                                   # the doctor checks bin/mishe-tauftauf too
        wrapper=(home/"bin"/name).read_text()
        assert str(p.current_link(home)) in wrapper and sha not in wrapper and sha not in seen[0]
        assert (home/"bin"/name).stat().st_mode & 0o111
    assert p.current_link(home).resolve()==repo.resolve()


def test_failed_default_activation_moves_the_pointer_back(tree,monkeypatch):
    repo,home,old,sha=tree
    oldsrc=home/"releases"/old;oldsrc.parent.mkdir(parents=True)
    _release(oldsrc,"old")                            # a clean release the pointer can name
    p.point(home,oldsrc)
    monkeypatch.setattr(p,"config_paths",lambda h:[])
    from mishe_tauftauf import runtime_cli
    monkeypatch.setattr(runtime_cli,"default_pythonpath",lambda:str(home/"releases"/old/"src"))
    monkeypatch.setattr(p.boundary,"invoke_arm_consumer",lambda *a:dict(result="success"))
    monkeypatch.setattr(p,"materialize",lambda h,r,s:(home/"releases"/s) if s==old else repo)
    monkeypatch.setattr(p,"reload_units",lambda:None)
    def flip_then_fail(h,r,source,s):
        p.point(h,source); raise ValueError("activation failed after the pointer moved")
    monkeypatch.setattr(p,"activate",flip_then_fail)
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],previous=old,
        probe=lambda *a,**k:dict(code=0,output="ok"),closure=lambda *a:None)
    assert r["phase"]=="rolled-back"
    assert p.current_link(home).resolve()==oldsrc.resolve()


def test_arm_consumer_probe_accepts_a_unit_that_names_the_stable_pointer_to_the_release(tmp_path,monkeypatch):
    from mishe_tauftauf import work_boundary as b
    release=tmp_path/"releases"/"abc"/"src";release.mkdir(parents=True)
    (tmp_path/"runtime").mkdir();(tmp_path/"runtime"/"current").symlink_to(tmp_path/"releases"/"abc")
    stamp=["10"]
    def output(argv,**kwargs):
        values={"ActiveState":"inactive","Environment":f"PYTHONPATH={tmp_path}/runtime/current/src MISHE_X=1","InvocationID":"",
                "ExecMainStartTimestampMonotonic":stamp[0],"ExecMainStatus":"0","Result":"success"}
        return values[argv[-2]]+"\n"
    monkeypatch.setattr(b.subprocess,"check_output",output)
    monkeypatch.setattr(b.subprocess,"run",lambda *a,**k:stamp.__setitem__(0,"20"))
    assert b.invoke_arm_consumer(release)["result"]=="success"           # unit names the pointer, caller names the release
    stamp[0]="10"
    with pytest.raises(ValueError):
        b.invoke_arm_consumer(tmp_path/"releases"/"other"/"src")          # a different release is still refused


def test_arm_unit_for_names_the_wanted_homes_arm_service(tmp_path, monkeypatch):
    """Plants share one user manager: tgft's arm consumer is tgft-arm, not mishe-arm.

    Probing mishe-arm for a tgft promotion failed observe ('arm consumer does
    not use intended release', tgft deliver 18:44Z) and rolled back.
    """
    from mishe_tauftauf import work_boundary as b
    units_dir = tmp_path / ".config" / "systemd" / "user"
    units_dir.mkdir(parents=True)
    main_home = tmp_path / "main-site"
    tgft_home = tmp_path / "tgft-site"
    (units_dir / "mishe-arm.service").write_text(
        f"[Service]\nEnvironment=MISHE_SEED_HOME={main_home}\n", encoding="utf-8")
    (units_dir / "tgft-arm.service").write_text(
        f"[Service]\nEnvironment=MISHE_SEED_HOME={tgft_home}\n", encoding="utf-8")
    monkeypatch.setattr(b.Path, "home", classmethod(lambda cls: tmp_path))
    assert b._arm_unit_for(tgft_home / "releases" / "abc" / "src") == "tgft-arm.service"
    assert b._arm_unit_for(main_home / "releases" / "abc" / "src") == "mishe-arm.service"
    assert b._arm_unit_for(Path("/release/src")) == "mishe-arm.service"

def test_revert_keeps_operator_wrapper_missing_from_older_snapshot(tree,monkeypatch):
    # 0d210604 revert (23:45Z): the pre-activation snapshot predates bin/mishe-tauftauf being tracked,
    # so restore_configuration treated the wrapper as new and deleted it, breaking the operator CLI.
    repo,home,old,sha=tree
    wrapper=home/"bin"/"mishe-tauftauf";wrapper.parent.mkdir(parents=True,exist_ok=True)
    wrapper.write_text("#!/bin/sh\nexec stable\n")
    monkeypatch.setattr(p,"reload_units",lambda:None)
    p.restore_configuration(home,{})
    assert wrapper.read_text()=="#!/bin/sh\nexec stable\n"


_REAL_ENSURE_DUAL_PROBE = p.ensure_dual_probe


@pytest.fixture(autouse=True)
def no_real_probe(monkeypatch):
    # The root-fs probe is host state: activation/restore tests never start, stop or shadow the real unit.
    monkeypatch.setattr(p, "ensure_dual_probe", lambda home, unit_dir=None: "stubbed")


@pytest.fixture(autouse=True)
def no_real_systemd_run(monkeypatch):
    # promote() without reviewer= reaches enqueue_review and schedule_review_retry, which start real user units
    # (mishe-release-review-*, mishe-release-review-retry-*) pointing at the test's tmp home: each test run leaked
    # units into the live release queue (2026-11-29, one per minute). Tests that need argv stub subprocess.run themselves.
    real_run = subprocess.run
    def run(argv, *args, **kwargs):
        if argv and argv[0] == "systemd-run":
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real_run(argv, *args, **kwargs)
    monkeypatch.setattr(p.subprocess, "run", run)


def _systemctl_recorder(monkeypatch, states):
    calls = []
    monkeypatch.setattr(p, "_probe_fields", lambda **kw: states.pop(0))
    monkeypatch.setattr(p.subprocess, "run", lambda argv, **k: calls.append(" ".join(argv)))
    return calls


def test_installed_probe_replaces_a_shadowing_transient(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / p.DUAL_PROBE; durable.write_text("unit")
    transient = "/run/user/1000/systemd/transient/mishe-dual-probe.service"
    calls = _systemctl_recorder(monkeypatch, [dict(FragmentPath=transient, ActiveState="active"),
                                              dict(FragmentPath=str(durable), ActiveState="active")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir) == "installed"
    assert calls == ["systemctl --user stop mishe-dual-probe.service", "systemctl --user daemon-reload",
                     "systemctl --user enable mishe-dual-probe.service", "systemctl --user start mishe-dual-probe.service"]


def test_installed_probe_already_loaded_is_only_started(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / p.DUAL_PROBE; durable.write_text("unit")
    calls = _systemctl_recorder(monkeypatch, [dict(FragmentPath=str(durable), ActiveState="inactive"),
                                              dict(FragmentPath=str(durable), ActiveState="active")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir) == "installed"
    assert not any("daemon-reload" in c or "stop " in c for c in calls)


def test_plant_prefix_probe_never_touches_the_main_probe(tmp_path, monkeypatch):
    # A bssh promotion once started mishe-dual-probe.service with the default name (2026-12-10).
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / "bssh-dual-probe.service"; durable.write_text("unit")
    calls = _systemctl_recorder(monkeypatch, [dict(FragmentPath=str(durable), ActiveState="active"),
                                              dict(FragmentPath=str(durable), ActiveState="active")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir, prefix="bssh") == "installed"
    assert calls and all("bssh-dual-probe.service" in c for c in calls)
    assert not any("mishe-dual-probe" in c for c in calls)


def test_installed_probe_still_activating_after_start_is_waited_out(tmp_path, monkeypatch):
    # deliver-run-014834 (2026-12-13): `systemctl start` returned while the probe
    # was still activating, and the immediate re-read failed the promotion.
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / p.DUAL_PROBE; durable.write_text("unit")
    _systemctl_recorder(monkeypatch, [dict(FragmentPath=str(durable), ActiveState="inactive"),
                                      dict(FragmentPath=str(durable), ActiveState="activating", SubState="start"),
                                      dict(FragmentPath=str(durable), ActiveState="active")])
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir) == "installed"


def test_installed_probe_never_active_fails_after_the_bound(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / p.DUAL_PROBE; durable.write_text("unit")
    clock = iter([0.0, 0.0, 91.0])
    _systemctl_recorder(monkeypatch, [dict(FragmentPath=str(durable), ActiveState="inactive"),
                                      dict(FragmentPath=str(durable), ActiveState="activating", SubState="start"),
                                      dict(FragmentPath=str(durable), ActiveState="activating", SubState="start")])
    monkeypatch.setattr(p.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(p.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="not running from its installed unit"):
        _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir)

def test_condition_skipped_probe_fails_immediately_instead_of_claiming_held(tmp_path, monkeypatch):
    # Returning "condition-held" let _promote continue into observe(), where probe_problems and
    # the arm consumer both reject the skipped unit, so the promotion still failed. Fail at
    # activation, immediately (no 90 s wait), and name the latch when it is present.
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); durable = unit_dir / p.DUAL_PROBE; durable.write_text("unit")
    _systemctl_recorder(monkeypatch, [dict(FragmentPath=str(durable), ActiveState="inactive"),
                                      dict(FragmentPath=str(durable), ActiveState="inactive", ConditionResult="no")])
    sleeps = []
    monkeypatch.setattr(p.time, "sleep", sleeps.append)
    with pytest.raises(RuntimeError, match="condition-skipped"):
        _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir)
    assert sleeps == []


def test_plant_prefix_transient_is_named_for_its_plant(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir()
    calls = _systemctl_recorder(monkeypatch, [dict(FragmentPath="", ActiveState="inactive")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir, prefix="bssh") == "transient"
    assert any("--unit=bssh-dual-probe.service" in c for c in calls)
    assert not any("mishe-dual-probe" in c for c in calls)


def test_unknown_probe_fragment_is_refused_not_guessed(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir(); (unit_dir / p.DUAL_PROBE).write_text("unit")
    calls = _systemctl_recorder(monkeypatch, [dict(FragmentPath="/etc/systemd/user/other.service", ActiveState="active")])
    with pytest.raises(RuntimeError, match="fragment UNKNOWN"):
        _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir)
    assert calls == []


def test_revert_without_installed_probe_restarts_the_transient(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir()
    calls = _systemctl_recorder(monkeypatch, [dict(ActiveState="inactive")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir) == "transient"
    assert len(calls) == 1 and calls[0].startswith("systemd-run --user --collect --unit=mishe-dual-probe.service")
    assert calls[0].endswith(f"/usr/bin/python3 {tmp_path / 'operator' / 'dual_probe.py'}")


def test_running_probe_without_installed_unit_is_left_alone(tmp_path, monkeypatch):
    unit_dir = tmp_path / "units"; unit_dir.mkdir()
    calls = _systemctl_recorder(monkeypatch, [dict(ActiveState="active")])
    assert _REAL_ENSURE_DUAL_PROBE(tmp_path, unit_dir) == "transient"
    assert calls == []


def _advance_tree(tmp_path):
    repo = tmp_path / "arepo"; repo.mkdir()
    git(repo, "init", "-q"); git(repo, "config", "user.name", "t"); git(repo, "config", "user.email", "t@e.org")
    (repo / "docs").mkdir(); (repo / "docs/a.md").write_text("a")
    git(repo, "add", "."); git(repo, "commit", "-qm", "base"); pin = git(repo, "rev-parse", "HEAD")
    (repo / "docs/b.md").write_text("b"); git(repo, "add", "."); git(repo, "commit", "-qm", "docs2"); c1 = git(repo, "rev-parse", "HEAD")
    (repo / "tests").mkdir(); (repo / "tests/t_x.py").write_text("x"); git(repo, "add", "."); git(repo, "commit", "-qm", "tests"); c2 = git(repo, "rev-parse", "HEAD")
    return repo, pin, c1, c2


def test_advance_target_takes_the_newest_commit_whatever_ci_or_paths_say(tmp_path):
    repo, pin, c1, c2 = _advance_tree(tmp_path)
    assert p.advance_candidates(repo, pin) == [c1, c2]
    assert p.advance_target(repo, pin) == (c2, None)
    (repo / "duties.json").write_text("{}"); git(repo, "add", "."); git(repo, "commit", "-qm", "mechanism")
    assert p.advance_target(repo, pin) == (git(repo, "rev-parse", "HEAD"), None)


def test_advance_target_is_pin_when_pin_is_head(tmp_path):
    repo, _pin, _c1, c2 = _advance_tree(tmp_path)
    assert p.advance_target(repo, c2) == (None, "pin-is-head")


def test_same_sha_repromotion_delivers_from_itself(tree):
    # 2026-12-15 f4a4e1f9: the pin already names the target, but that
    # promotion died before confirming activation. The cadence retry
    # re-promotes the sha from itself (previous == sha, empty diff).
    repo, home, old, sha = tree
    pins = [sha]
    def activate(source, target): pins[0] = target
    def probe(argv, **kw): return dict(code=0, output="ok")
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=sha, activate=activate, probe=probe, reviewer=lambda *a: None,
                  closure=lambda *a: None)
    assert r["phase"] == "delivered" and r["activated"] is True and r["paths"] == []
    assert pins[0] == sha




def _hold_dispatch_lock(home):
    import fcntl
    from mishe_tauftauf.core.state import DispatchStore
    path = DispatchStore(home / "dispatch").lock_path
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def test_held_lock_with_no_wait_refuses_at_once_while_a_wake_holds_the_lock(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    try:
        with pytest.raises(p.DeliveryBusy):
            with p.held_delivery_lock(tmp_path, 0):
                pass
    finally:
        handle.close()
    assert not (tmp_path / "hold").exists()


def test_held_lock_waits_under_a_hold_for_the_running_wake_and_releases_the_hold(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    seen = {"hold_while_waiting": None, "sleeps": 0}

    def sleep(_):
        seen["sleeps"] += 1
        seen["hold_while_waiting"] = (tmp_path / "hold").exists()
        handle.close()   # the wake settles

    from mishe_tauftauf import wake
    resumed = []
    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 60, sleep=sleep, patience_s=0):
            assert (tmp_path / "hold").exists()
    finally:
        mp.undo()
    assert seen["sleeps"] == 1 and seen["hold_while_waiting"] is True
    assert not (tmp_path / "hold").exists() and resumed == [True]


def test_held_lock_releases_its_hold_before_the_dispatch_lock(tmp_path):
    """A wake queued behind the exclusive lock checks for ``hold`` as soon as it acquires it.

    Releasing the lock before unlinking its own hold made every queued wake see the
    just-finished promotion's hold and skip (2026-12-18 00:58:41Z: 9 roles at once), burning
    a start slot and needing a replay start. Observed at the lock's exit path: the hold must
    already be gone when the exclusive lock is let go.
    """
    from contextlib import contextmanager
    handle = _hold_dispatch_lock(tmp_path)
    seen = {}

    def sleep(_):
        handle.close()   # the wake settles; the next attempt acquires the lock

    real_lock = p.delivery_lock

    @contextmanager
    def observed_lock(home, *, shared=False):
        cm = real_lock(home, shared=shared)
        cm.__enter__()
        try:
            yield
        finally:
            seen["hold_at_lock_release"] = (tmp_path / "hold").exists()
            cm.__exit__(None, None, None)

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(p, "delivery_lock", observed_lock)
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 60, sleep=sleep, patience_s=0):
            assert (tmp_path / "hold").exists()
    finally:
        mp.undo()
        handle.close()
    assert seen["hold_at_lock_release"] is False
    assert not (tmp_path / "hold").exists()


def test_held_lock_gives_up_when_the_wake_never_settles_and_still_releases_the_hold(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with pytest.raises(p.DeliveryBusy):
            with p.held_delivery_lock(tmp_path, 0.01, sleep=lambda s: None, patience_s=0):
                pass
    finally:
        mp.undo()
        handle.close()
    assert not (tmp_path / "hold").exists()


def test_held_lock_adopts_a_preheld_promotion_hold_and_releases_it(tmp_path, monkeypatch):
    """The hold written at promotion start is owned by held_delivery_lock, not rewritten."""
    from mishe_tauftauf import wake
    resumed = []
    monkeypatch.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    monkeypatch.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    text, started = p.write_promotion_hold(tmp_path)
    assert text is not None and (tmp_path / "hold").read_text() == text
    assert p.write_promotion_hold(tmp_path) == (None, None)  # exclusive: never overwrites
    timings = {}
    with p.held_delivery_lock(tmp_path, 60, timings=timings, preheld=text, preheld_at=started):
        assert (tmp_path / "hold").read_text() == text
    assert not (tmp_path / "hold").exists()
    assert timings["hold_started_at"] == started
    assert resumed == [True]


def test_promote_fences_new_wakes_during_the_check_and_releases_on_failure(tree, monkeypatch):
    repo, home, old, sha = tree
    from mishe_tauftauf import wake
    resumed = []
    monkeypatch.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    monkeypatch.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    script = ("import os,pathlib,sys\n"
              "h=pathlib.Path(os.environ['MISHE_SEED_HOME'])/'hold'\n"
              "sys.exit(1 if h.exists() and h.read_text().startswith('promotion:') else 7)\n")
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", script], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
                  closure=lambda *a: None)
    assert r["phase"] == "check-failed" and r["check"]["code"] == 1
    assert not (home / "hold").exists()
    assert resumed == [True]


def test_promote_keeps_one_hold_from_check_through_activation(tree, monkeypatch):
    repo, home, old, sha = tree
    from mishe_tauftauf import wake
    resumed = []
    monkeypatch.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    monkeypatch.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    script = ("import os,pathlib,sys\n"
              "h=pathlib.Path(os.environ['MISHE_SEED_HOME'])/'hold'\n"
              "if not h.exists(): sys.exit(7)\n"
              "(h.parent/'check_hold.txt').write_text(h.read_text())\n")
    seen = {}
    def activate(source, target):
        seen["hold"] = (home / "hold").read_text()
    def probe(argv, **kw):
        return dict(code=0, output="ok")
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", script], observe=["probe"],
                  previous=old, activate=activate, probe=probe, reviewer=lambda *a: None,
                  closure=lambda *a: None, wait_s=60)
    assert r["phase"] == "delivered"
    assert seen["hold"] == (home / "check_hold.txt").read_text()
    assert r["lock_wait"]["hold_started_at"] <= r["check"]["at"]
    assert not (home / "hold").exists()
    assert resumed == [True]


def test_promote_does_not_clobber_or_release_a_manual_hold(tree, monkeypatch):
    repo, home, old, sha = tree
    (home / "hold").write_text("operator: covered 16:00-16:10\n")
    from mishe_tauftauf import wake
    resumed = []
    monkeypatch.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    monkeypatch.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", "import sys; sys.exit(3)"],
                  observe=["probe"], previous=old, activate=lambda *a: None,
                  probe=lambda *a, **k: dict(code=0, output="ok"), closure=lambda *a: None)
    assert r["phase"] == "check-failed"
    assert (home / "hold").read_text() == "operator: covered 16:00-16:10\n"
    assert resumed == []


def test_a_manual_hold_written_in_the_claim_window_is_neither_overwritten_nor_released(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    real_open = os.open

    def racing_open(path, flags, mode=0o777):
        # The human's `mishe hold on` lands between the exists() check and our create.
        (tmp_path / "hold").write_text("operator: covered 16:00-16:10\n")
        return real_open(path, flags, mode)

    mp.setattr(p.os, "open", racing_open)
    try:
        with pytest.raises(p.DeliveryBusy):
            with p.held_delivery_lock(tmp_path, 0.01, sleep=lambda s: None, patience_s=0):
                pass
    finally:
        mp.undo()
        handle.close()
    assert (tmp_path / "hold").read_text() == "operator: covered 16:00-16:10\n"


def test_a_delivered_promotion_publishes_the_outcome_signal_as_an_edge_per_sha(tree):
    from mishe_tauftauf import signal_store
    repo,home,old,sha=tree
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,activate=lambda *a:None,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    reading=signal_store.recorded(home, "moving-pin-delivery")
    assert r["phase"]=="delivered" and reading["value"]=="VERIFIED" and reading["event"]==sha+":delivered"
    (repo/"docs/page2.md").write_text("two"); git(repo,"add","."); git(repo,"commit","-qm","two")
    second=git(repo,"rev-parse","HEAD")
    p.promote(home,repo,second,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=sha,activate=lambda *a:None,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    assert signal_store.recorded(home, "moving-pin-delivery")["event"]==second+":delivered"


def test_a_failed_check_publishes_failed_and_a_missing_signal_never_raises(tree):
    from mishe_tauftauf import signal_store
    repo,home,old,sha=tree
    r=p.promote(home,repo,sha,check=[sys.executable,"-c","raise SystemExit(3)"],observe=["probe"],
        previous=old,activate=lambda *a:None,closure=lambda *a:None)
    assert r["phase"]=="check-failed" and "signal_error" in r        # not registered: recorded, not raised
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    p.promote(home,repo,sha,check=[sys.executable,"-c","raise SystemExit(3)"],observe=["probe"],
        previous=old,activate=lambda *a:None,closure=lambda *a:None)
    assert signal_store.recorded(home, "moving-pin-delivery")["value"]=="FAILED"


def test_a_failed_promotion_writes_the_outcome_detail_and_a_delivered_one_clears_it(tree):
    from mishe_tauftauf import signal_store
    repo,home,old,sha=tree
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    detail=home/"signals"/"moving-pin-delivery.detail"
    failing=("import sys; print('collected 2 items'); print('FAILED tests/test_x.py::test_y'); sys.exit(1)")
    p.promote(home,repo,sha,check=[sys.executable,"-c",failing],observe=["probe"],
        previous=old,activate=lambda *a:None,closure=lambda *a:None)
    text=detail.read_text()                                          # the woken reviewer reads sha, phase and reason
    assert sha[:8] in text and "check-failed" in text and "FAILED tests/test_x.py::test_y" in text
    # The cause is in the reading too, not only the detail file: the dashboard prints
    # Signal.reason, so an empty reason read as "no cause was recorded" (witness DM 313916).
    reading=signal_store.recorded(home, "moving-pin-delivery")
    assert reading["value"]=="FAILED" and reading["reason"]==text.strip()
    p.promote(home,repo,sha,check=[sys.executable,"-c","assert True"],observe=["probe"],
        previous=old,activate=lambda *a:None,probe=lambda *a,**k:dict(code=0,output="ok"),
        reviewer=lambda *a:None,closure=lambda *a:None)
    assert not detail.exists()                                       # a fresh VERIFIED is not shown a stale failure


def test_a_quiet_gap_inside_the_patience_window_is_taken_without_ever_holding_wakes(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    seen = {"sleeps": 0, "hold_ever": False}

    def sleep(_):
        seen["sleeps"] += 1
        seen["hold_ever"] = seen["hold_ever"] or (tmp_path / "hold").exists()
        if seen["sleeps"] == 3:
            handle.close()   # the running wake ends: a gap

    # An unavailable probe keeps the poll: with a known holder the skip rule fences at once.
    with p.held_delivery_lock(tmp_path, 60, sleep=sleep, patience_s=600,
                              holder_probe=lambda home: {"available": False, "holders": []}):
        assert not (tmp_path / "hold").exists()
    assert seen["sleeps"] == 3 and seen["hold_ever"] is False
    assert not (tmp_path / "hold").exists()


def test_with_no_gap_the_hold_starts_only_after_the_patience_window(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    now = {"t": 0.0}
    seen = {"hold_at": None}

    def clock():
        return now["t"]

    def sleep(_):
        now["t"] += 100.0
        if (tmp_path / "hold").exists() and seen["hold_at"] is None:
            seen["hold_at"] = now["t"]
            handle.close()

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 3000, sleep=sleep, patience_s=300, clock=clock,
                                  holder_probe=lambda home: {"available": False, "holders": []}):
            pass
    finally:
        mp.undo()
    assert seen["hold_at"] is not None and seen["hold_at"] >= 300.0
    assert not (tmp_path / "hold").exists()


def test_default_quiet_poll_writes_the_hold_after_two_minutes_not_ten(tmp_path):
    """A 600 s grace admitted a mean 2.90 wake starts that lengthened 30 fences (2026-11-20)."""
    handle = _hold_dispatch_lock(tmp_path)
    now = {"t": 0.0}
    seen = {"hold_at": None}

    def clock():
        return now["t"]

    def sleep(_):
        now["t"] += 100.0
        if (tmp_path / "hold").exists() and seen["hold_at"] is None:
            seen["hold_at"] = now["t"]
            handle.close()

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 3000, sleep=sleep, clock=clock,
                                  holder_probe=lambda home: {"available": False, "holders": []}):
            pass
    finally:
        mp.undo()
    assert seen["hold_at"] == 300.0   # hold written at 200 s; observed at the next sleep
    assert not (tmp_path / "hold").exists()


def test_quiet_poll_is_skipped_when_three_holders_hold_at_first_refusal(tmp_path):
    """2026-12-12: 0/132 busy promotions at >=3 holders found a gap in 120 s, so
    the poll is pure cost there; the hold is written at once and recorded."""
    handle = _hold_dispatch_lock(tmp_path)
    now = {"t": 0.0}
    seen = {"hold_at": None}
    timings = {}

    def clock():
        return now["t"]

    def sleep(_):
        now["t"] += 100.0
        if (tmp_path / "hold").exists() and seen["hold_at"] is None:
            seen["hold_at"] = now["t"]
            handle.close()

    def probe(home):
        return {"available": True, "holders": [{"pid": str(i)} for i in range(5)]}

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 3000, sleep=sleep, clock=clock,
                                  holder_probe=probe, timings=timings):
            pass
    finally:
        mp.undo()
    assert seen["hold_at"] == 100.0   # hold written at 0 s; observed at the next sleep
    assert timings["quiet_poll_skipped"] is True
    assert timings["quiet_poll_skip_holders"] == 5
    assert not (tmp_path / "hold").exists()


def test_quiet_poll_still_runs_when_the_holder_probe_is_unavailable(tmp_path):
    """A busy lock with no readable holder count still gets the full poll: the
    2026-12-15 skip rule fires only on a known holder (0/176 busy promotions
    found a gap at any known count, but an unprobed refusal proves nothing)."""
    handle = _hold_dispatch_lock(tmp_path)
    now = {"t": 0.0}
    seen = {"hold_at": None}
    timings = {}

    def clock():
        return now["t"]

    def sleep(_):
        now["t"] += 100.0
        if (tmp_path / "hold").exists() and seen["hold_at"] is None:
            seen["hold_at"] = now["t"]
            handle.close()

    def probe(home):
        return {"available": False, "holders": []}

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 3000, sleep=sleep, clock=clock,
                                  holder_probe=probe, timings=timings):
            pass
    finally:
        mp.undo()
    assert seen["hold_at"] == 300.0   # default 120 s poll: hold at 200 s, seen next sleep
    assert timings["quiet_poll_skipped"] is False
    assert timings["quiet_poll_skip_holders"] is None
    assert not (tmp_path / "hold").exists()



def test_a_foreign_hold_is_left_alone_and_never_resumed(tmp_path):
    """Regression (2026-11-17 12:27-12:32Z): the delivery wrote its promotion hold
    after patience, unconditionally, and unlinked it in `finally`. A manual
    `mishe hold on` — or plant_boot's boot-guard hold — is already stopping wakes;
    overwriting it and then unlinking resumes wakes its owner still wants held."""
    handle = _hold_dispatch_lock(tmp_path)
    manual = "authorized reboot: waiting for current-boot guard admission\n"
    (tmp_path / "hold").write_text(manual)
    resumed = []

    from mishe_tauftauf import wake
    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with pytest.raises(p.DeliveryBusy):
            with p.held_delivery_lock(tmp_path, 0.01, sleep=lambda s: None, patience_s=0):
                pass
    finally:
        mp.undo()
        handle.close()
    assert (tmp_path / "hold").read_text() == manual
    assert resumed == []


def test_a_hold_rewritten_while_the_delivery_waited_is_left_to_its_new_owner(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    now = {"t": 0.0}
    resumed = []

    def clock():
        return now["t"]

    def sleep(_):
        now["t"] += 100.0
        hold = tmp_path / "hold"
        if hold.exists() and "manual" not in hold.read_text():
            hold.write_text("manual hold\n")
            handle.close()   # the wake settles after the manual hold appears

    from mishe_tauftauf import wake
    import pytest as _pytest
    mp = _pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 1000, sleep=sleep, patience_s=100, clock=clock):
            pass
    finally:
        mp.undo()
        handle.close()
    assert (tmp_path / "hold").read_text() == "manual hold\n"
    assert resumed == []


def test_lock_holder_info_reads_pid_and_argv_from_proc_and_ps(tmp_path):
    calls = []

    class Result:
        def __init__(self, code, out):
            self.returncode = code; self.stdout = out; self.stderr = ""

    def runner(argv, **kw):
        calls.append(argv)
        if argv[0] == "ps": return Result(0, " 1111 mishe-wake --role health\n 2222 mishe-deliver promote\n")
        raise AssertionError(argv)

    proc = tmp_path / "proc"
    (proc / "1111").mkdir(parents=True)
    (proc / "stat").write_text("cpu 1 2 3\nbtime 1000\n")
    # field 22 of /proc/<pid>/stat is starttime in clock ticks since boot
    (proc / "1111" / "stat").write_text("1111 (mishe-wake) S 1 1111 1111 0 -1 0 0 0 0 0 100 100 0 0 20 0 1 0 200 0 0\n")
    info = p._lock_holder_info(tmp_path, runner=runner, clock=lambda: 1060.0,
                              proc=proc, open_pids=lambda path, root: ["1111", "2222"])
    assert info["available"] is True
    assert info["holders"] == [
        dict(pid="1111", argv="mishe-wake --role health", elapsed_s=round(1060.0 - (1000 + 200 / os.sysconf("SC_CLK_TCK")), 1)),
        dict(pid="2222", argv="mishe-deliver promote", elapsed_s=None),
    ]
    assert calls[0][0] == "ps"


def test_lock_holder_info_records_unavailable_without_raising(tmp_path):
    info = p._lock_holder_info(tmp_path, open_pids=lambda path, root: None)
    assert info["available"] is False and "procfs" in info["reason"]

    def missing(*a, **k): raise FileNotFoundError("ps")
    info = p._lock_holder_info(tmp_path, runner=missing, open_pids=lambda path, root: ["1111"])
    assert info["available"] is True and "ps unavailable" in info["reason"]
    assert [h["pid"] for h in info["holders"]] == ["1111"]


def test_lock_holder_info_records_lock_age_from_the_started_dispatch_record(tmp_path):
    class Result:
        def __init__(self, code, out):
            self.returncode = code; self.stdout = out; self.stderr = ""

    def runner(argv, **kw):
        return Result(0, " 1111 /venv/bin/python -m mishe_tauftauf wake health --timeout 1800\n")

    dispatch = tmp_path / "dispatch"
    dispatch.mkdir()
    record = dispatch / "health.json"
    record.write_text(json.dumps({"role": "health", "key": "k", "state": "started",
                                  "detail": "", "pid": 9999, "attempt": 1}))
    os.utime(record, (1000.0, 1000.0))
    proc = tmp_path / "proc"
    (proc / "1111").mkdir(parents=True)
    (proc / "stat").write_text("btime 1000\n")
    (proc / "1111" / "stat").write_text("1111 (python) S 1 1111 1111 0 -1 0 0 0 0 0 10 10 0 0 20 0 1 0 0 0 0\n")
    info = p._lock_holder_info(tmp_path, runner=runner, clock=lambda: 1060.0,
                               proc=proc, open_pids=lambda path, root: ["1111"])
    holder = info["holders"][0]
    assert holder["elapsed_s"] == 60.0
    assert holder["held_s"] == 60.0


def test_lock_holder_info_keeps_other_ages_when_one_holder_is_gone(tmp_path):
    """A holder that exits between the scan and the read is UNKNOWN for itself only."""
    class Result:
        def __init__(self, code, out):
            self.returncode = code; self.stdout = out; self.stderr = ""

    def runner(argv, **kw):
        return Result(0, " 1111 wake a\n 2222 wake b\n")

    proc = tmp_path / "proc"
    (proc / "1111").mkdir(parents=True)
    (proc / "stat").write_text("btime 1000\n")
    (proc / "1111" / "stat").write_text("1111 (wake) S 1 1111 1111 0 -1 0 0 0 0 0 10 10 0 0 20 0 1 0 0 0 0\n")
    info = p._lock_holder_info(tmp_path, runner=runner, clock=lambda: 1060.0, proc=proc,
                               open_pids=lambda path, root: ["1111", "2222"])
    assert [(h["pid"], h["elapsed_s"]) for h in info["holders"]] == [("1111", 60.0), ("2222", None)]



def test_lock_holder_info_clock_default_resolves_at_call_time(tmp_path, monkeypatch):
    """A patched ``p.time.time`` must reach the default clock, not an import-time binding.

    ``def f(clock=time.time)`` binds the function object at import, so every test
    that patches ``p.time.time`` would silently read the real wall clock. The
    default is a sentinel resolved inside the call instead.
    """
    class Result:
        def __init__(self, code, out):
            self.returncode = code; self.stdout = out; self.stderr = ""

    proc = tmp_path / "proc"
    (proc / "1111").mkdir(parents=True)
    (proc / "stat").write_text("btime 1000\n")
    (proc / "1111" / "stat").write_text("1111 (wake) S 1 1111 1111 0 -1 0 0 0 0 0 10 10 0 0 20 0 1 0 0 0 0\n")
    monkeypatch.setattr(p.time, "time", lambda: 1060.0)
    info = p._lock_holder_info(tmp_path, runner=lambda argv, **kw: Result(0, " 1111 wake a\n"),
                               proc=proc, open_pids=lambda path, root: ["1111"])
    assert info["holders"][0]["elapsed_s"] == 60.0

def test_held_lock_give_up_attaches_holder_info_to_delivery_busy(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    seen = {}

    def probe(home):
        seen["home"] = home
        return dict(available=True, holders=[dict(pid="1", argv="wake")])

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with pytest.raises(p.DeliveryBusy) as caught:
            with p.held_delivery_lock(tmp_path, 0.01, sleep=lambda s: None, patience_s=0, holder_probe=probe):
                pass
    finally:
        mp.undo()
        handle.close()
    assert seen["home"] == tmp_path
    assert caught.value.holders == dict(available=True, holders=[dict(pid="1", argv="wake")])
    assert not (tmp_path / "hold").exists()


def test_promotion_records_lock_holder_and_phase_on_delivery_busy(tree, monkeypatch):
    from mishe_tauftauf import signal_store
    repo, home, old, sha = tree
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])

    def lock(home_arg, wait_s, **kw):
        exc = p.DeliveryBusy("busy")
        exc.holders = dict(available=True, holders=[dict(pid="4242", argv="mishe-wake --role senses")])
        raise exc

    monkeypatch.setattr(p, "held_delivery_lock", lock)
    with pytest.raises(p.DeliveryBusy):
        p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
                  reviewer=lambda *a: None, closure=lambda *a: None, wait_s=2400)
    records = list((home / "work/releases").glob("*.json"))
    assert len(records) == 1
    record = read_json(records[0])
    assert record["phase"] == "delivery-busy"
    assert record["held_delivery_lock_holder"]["holders"][0]["pid"] == "4242"
    # The raise must still publish: otherwise the signal keeps the previous reading (often VERIFIED).
    reading = signal_store.recorded(home, "moving-pin-delivery")
    assert reading["value"] == "FAILED" and reading["event"] == sha + ":delivery-busy"
    detail = (home / "signals" / "moving-pin-delivery.detail").read_text()
    assert sha[:8] in detail and "delivery-busy" in detail and "2400s activation hold" in detail


def test_a_refused_promotion_records_the_wait_it_actually_did_not_do(tree, monkeypatch):
    """waiting_since is stamped before the wait, so a refusal must carry its own elapsed time.

    The zero-hold driver (wait_s 0, as in a delivery request) gives up at the first busy poll,
    seconds after waiting_since. checks/pin-delivery.py ages waiting-for-wakes from waiting_since,
    so without this field a dead refusal read as a healthy wait for up to --stuck-min
    (field-review 2026-12-11, sha 240cacfe: waiting_since 23:12:32, refused instantly).
    """
    repo, home, old, sha = tree
    now = [1000.0]
    monkeypatch.setattr(p.time, "time", lambda: now[0])

    def lock(home_arg, wait_s, **kw):
        now[0] += 2.5   # the 5 s busy poll before giving up
        raise p.DeliveryBusy("dispatch lock busy")

    monkeypatch.setattr(p, "held_delivery_lock", lock)
    with pytest.raises(p.DeliveryBusy):
        p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
                  reviewer=lambda *a: None, closure=lambda *a: None, wait_s=0)
    record = read_json(next((home / "work/releases").glob("*.json")))
    assert record["phase"] == "delivery-busy"
    assert record["wait_elapsed_s"] == 2.5


def test_the_activation_hold_outlasts_the_wake_hard_cap(tree):
    """A wake may legally hold the dispatch lock for the site's hard cap.

    34 promotions recorded ``delivery-busy`` through 2026-12-06 because the
    activation hold was a fixed 2400 s while a wake's own cap was 3300 s and the
    site cap 4200 s: a passing suite was thrown away while a legal wake still ran.
    The bound must come from the route table.
    """
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"health": [{"engine": "claude", "model": "claude-haiku-5-5", "account": None}]}}))
    assert p.activation_hold_s(home) == 4200 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S


def test_the_activation_hold_follows_the_longest_candidate_cap(tree):
    """The live table's shape: site horizon 4200 s but every candidate is capped at 2100 s.

    The site value is only the upper limit on candidate caps; no wake can legally run past
    2100 s, so a hold of 4200 s + poll fences every new wake start for 37 minutes longer than
    any running holder can last (past the 1800 s wake-starvation bound). The bound is the
    longest candidate ceiling plus the quiet poll.
    """
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"health": [{"engine": "claude", "model": "claude-haiku-5-5", "account": None,
                               "hard_timeout_s": 2100}],
                   "docs": [{"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash",
                             "account": "go-a", "hard_timeout_s": 2100}]}}))
    assert p.activation_hold_s(home) == 2100 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S


def test_the_activation_hold_covers_wake_startup_and_teardown_inside_the_lock(tree):
    """A hard-capped wake can hold the shared dispatch lock past its engine ceiling.

    wake-genome-1798215526610395801 spanned 2,326 s against a 2,100 s ceiling
    (+226 s startup/teardown while the supervisor held the lock shared), which
    exceeded the old 2,100 + 120 = 2,220 s hold and could throw away a passing
    suite if the check stage was short or a wake started late inside the hold.
    """
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"health": [{"engine": "claude", "model": "claude-haiku-5-5", "account": None,
                               "hard_timeout_s": 2100}],
                   "docs": [{"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash",
                             "account": "go-a", "hard_timeout_s": 2100}]}}))
    assert p.activation_hold_s(home) >= 2326


def test_a_candidate_cap_below_the_soft_deadline_does_not_shorten_the_activation_bound(tree):
    """A ceiling under the 1800 s soft deadline does not shorten a wake; it is cut at the soft deadline."""
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"novice": [{"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash",
                               "account": "go-a", "hard_timeout_s": 1500}]}}))
    assert p.activation_hold_s(home) == 1800 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S


def test_the_activation_hold_takes_the_widest_candidate_cap(tree):
    """One role's candidate may run longer than another's; the hold outlasts the longest of them."""
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"health": [{"engine": "claude", "model": "claude-haiku-5-5", "account": None,
                               "hard_timeout_s": 2100}],
                   "docs": [{"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash",
                             "account": "go-a", "hard_timeout_s": 3600},
                            {"engine": "omp", "model": "opencode-go/deepseek-v4.1-flash",
                             "account": "go-a", "hard_timeout_s": 1200}]}}))
    assert p.activation_hold_s(home) == 3600 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S


def test_the_activation_hold_falls_back_when_the_route_table_is_unreadable(tree, monkeypatch):
    # The reader retries an undecodable table for ROUTE_TORN_READ_RETRY_S (30 s) because humans and
    # minds edit it in place; this test asserts the fallback, not the wait, so shorten the retry.
    monkeypatch.setattr(engine_router, "ROUTE_TORN_READ_RETRY_S", 0.2)
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text('{"version": 1, "roles": {,}}')
    assert p.activation_hold_s(home) == p.ACTIVATION_HOLD_S


def test_the_activation_hold_falls_back_when_there_is_no_route_table(tree):
    repo, home, old, sha = tree
    assert p.activation_hold_s(home) == p.ACTIVATION_HOLD_S


def test_a_promotion_records_the_activation_hold_it_used(tree, monkeypatch):
    repo, home, old, sha = tree
    (home / "engine").mkdir()
    (home / "engine" / "routes.json").write_text(json.dumps(
        {"version": 1, "cool_off_s": 1800, "hard_timeout_s": 4200,
         "roles": {"health": [{"engine": "claude", "model": "claude-haiku-5-5", "account": None}]}}))
    seen = {}

    def lock(home_arg, wait_s, **kw):
        seen["wait_s"] = wait_s
        return _NoHold()

    class _NoHold:
        def __enter__(self):
            return None

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(p, "held_delivery_lock", lock)
    p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
              previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
              reviewer=lambda *a: None, closure=lambda *a: None,
              wait_s=p.activation_hold_s(home))
    assert seen["wait_s"] == 4200 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S
    record = read_json(list((home / "work/releases").glob("*.json"))[0])
    assert record["activation_hold_s"] == 4200 + p.QUIET_POLL_S + p.WAKE_LOCK_OVERHEAD_S


def test_a_failed_import_closure_publishes_failed(tree):
    from mishe_tauftauf import signal_store
    repo, home, old, sha = tree
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])

    def broken_closure(source, env):
        raise ValueError("committed import closure failed: No module named missing")

    with pytest.raises(ValueError, match="import closure failed"):
        p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
                  reviewer=lambda *a: None, closure=broken_closure)
    reading = signal_store.recorded(home, "moving-pin-delivery")
    assert reading["value"] == "FAILED" and reading["event"] == sha + ":check-failed"
    assert "import closure failed" in (home / "signals" / "moving-pin-delivery.detail").read_text()


def test_a_source_mutated_during_checks_publishes_failed(tree, monkeypatch):
    from mishe_tauftauf import signal_store
    repo, home, old, sha = tree
    signal_store.register(home, "moving-pin-delivery", max_age=7200, subscribers=["field-review"])
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    mutating = "open('mutated-during-check','w').write('x')"
    with pytest.raises(ValueError, match="committed source changed during checks"):
        p.promote(home, repo, sha, check=[sys.executable, "-c", mutating], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output="ok"),
                  reviewer=lambda *a: None, closure=lambda *a: None)
    reading = signal_store.recorded(home, "moving-pin-delivery")
    assert reading["value"] == "FAILED" and reading["event"] == sha + ":check-mutated-source"
    assert "check-mutated-source" in (home / "signals" / "moving-pin-delivery.detail").read_text()

def test_stale_hold_with_a_dead_writer_pid_is_cleared_when_the_dispatch_lock_is_free(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text(f"{p.HOLD_TEXT}\npid=999999 started=1\n")
    assert p.clear_stale_hold(tmp_path, pid_alive=lambda pid: False) is True
    assert not hold.exists()


def test_hold_with_a_live_writer_pid_is_kept(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text(f"{p.HOLD_TEXT}\npid=4242 started=1\n")
    assert p.clear_stale_hold(tmp_path, pid_alive=lambda pid: True) is False
    assert hold.exists()


def test_dead_writer_hold_is_kept_while_a_wake_holds_the_dispatch_lock(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text(f"{p.HOLD_TEXT}\npid=999999 started=1\n")
    handle = _hold_dispatch_lock(tmp_path)
    try:
        assert p.clear_stale_hold(tmp_path, pid_alive=lambda pid: False) is False
    finally:
        handle.close()
    assert hold.exists()


def test_legacy_hold_without_pid_is_kept_when_fresh_and_cleared_when_old(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text(f"{p.HOLD_TEXT}\n")
    assert p.clear_stale_hold(tmp_path, now=lambda: hold.stat().st_mtime + 10) is False
    assert hold.exists()
    assert p.clear_stale_hold(tmp_path, now=lambda: hold.stat().st_mtime + 7200) is True
    assert not hold.exists()


def test_manual_hold_is_never_auto_cleared_even_when_old(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text("freeze for deploy\n")
    assert p.clear_stale_hold(tmp_path, now=lambda: hold.stat().st_mtime + 7200) is False
    assert hold.exists()


def test_manual_hold_with_pid_like_text_is_never_auto_cleared(tmp_path):
    hold = tmp_path / "hold"
    hold.write_text("freeze for deploy pid=999999\n")
    assert p.clear_stale_hold(tmp_path, pid_alive=lambda pid: False,
                              now=lambda: hold.stat().st_mtime + 7200) is False
    assert hold.exists()


def test_held_lock_writes_the_writer_pid_into_the_hold(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    seen = {}

    def sleep(_):
        seen["text"] = (tmp_path / "hold").read_text()
        handle.close()

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    mp.setattr(wake, "resume_owed", lambda *a, **k: None)
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    try:
        with p.held_delivery_lock(tmp_path, 60, sleep=sleep, patience_s=0):
            pass
    finally:
        mp.undo()
    assert f"pid={os.getpid()} " in seen["text"]
    assert seen["text"].startswith(p.HOLD_TEXT)

def test_held_lock_adopts_a_dead_promotion_writers_hold_and_releases_it(tmp_path):
    # 2026-12-14 07:48Z ca31eafa: the promotion's pid 3319204 died inside its
    # fence wait, leaving its promotion hold. The next promotion (a96c771c)
    # fenced on that orphan (held=True, held_text=None), so nothing released
    # it when it finished and no wake could start 07:48-08:18Z. The successor
    # must adopt those exact bytes and release them on exit, like its own hold.
    handle = _hold_dispatch_lock(tmp_path)
    orphan = f"{p.HOLD_TEXT}\npid=999999 started=1797234503\n"
    (tmp_path / "hold").write_text(orphan)
    timings = {}

    def sleep(_):
        handle.close()   # the running wake settles

    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    resumed = []
    mp.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    mp.setattr(p, "_pid_alive", lambda pid: False)
    try:
        with p.held_delivery_lock(tmp_path, 60, sleep=sleep, patience_s=0, timings=timings):
            assert (tmp_path / "hold").read_text() == orphan
    finally:
        mp.undo()
    assert timings.get("adopted_stale_hold") is True
    assert not (tmp_path / "hold").exists() and resumed == [True]


def test_held_lock_never_adopts_a_live_promotion_writers_hold(tmp_path):
    handle = _hold_dispatch_lock(tmp_path)
    live = f"{p.HOLD_TEXT}\npid=4242 started=1\n"
    (tmp_path / "hold").write_text(live)
    from mishe_tauftauf import wake
    mp = pytest.MonkeyPatch()
    resumed = []
    mp.setattr(wake, "resume_owed", lambda *a, **k: resumed.append(True))
    mp.setattr("mishe_tauftauf.roles.declared", lambda home: [])
    mp.setattr(p, "_pid_alive", lambda pid: True)
    try:
        with pytest.raises(p.DeliveryBusy):
            with p.held_delivery_lock(tmp_path, 0.01, sleep=lambda s: None, patience_s=0):
                pass
    finally:
        mp.undo()
        handle.close()
    assert (tmp_path / "hold").read_text() == live and resumed == []


def test_adoptable_hold_only_claims_bytes_the_busy_poll_already_saw(tmp_path):
    # A hold written between the busy poll and the fence point belongs to its
    # writer: the exclusive create must leave it alone, so adoption requires
    # the poll's exact text to still be on disk. Without that guard a manual
    # `mishe hold on` (or a fresh promotion's hold) racing the fence window
    # would be adopted, released on the way out, and wakes resumed under it.
    orphan = f"{p.HOLD_TEXT}\npid=999999 started=1797234503\n"
    assert p._adoptable_promotion_hold(tmp_path, None) is None
    (tmp_path / "hold").write_text(orphan)
    mp = pytest.MonkeyPatch()
    mp.setattr(p, "_pid_alive", lambda pid: False)
    try:
        assert p._adoptable_promotion_hold(tmp_path, None) is None
        assert p._adoptable_promotion_hold(tmp_path, "manual: keep the fence\n") is None
        assert p._adoptable_promotion_hold(tmp_path, orphan) == orphan
        (tmp_path / "hold").write_text("manual: keep the fence\n")
        assert p._adoptable_promotion_hold(tmp_path, orphan) is None
    finally:
        mp.undo()


def test_promote_does_not_overwrite_a_review_merged_after_its_last_save(tmp_path, tree, monkeypatch):
    # promote() used to rewrite the whole record after _promote returned and its delivery
    # lock closed, so a review poll's verdict merged in that gap was replaced by the stale
    # copy with review_pending still true.
    repo, home, old, sha = tree

    def merge_between(home_, record):
        path = home_ / "work/releases" / f"{record['id']}.json"
        current = read_json(path)
        current.update(review_pending=False, review=dict(verdict="OK"))
        write_json(path, current)
        return dict()

    monkeypatch.setattr(p, "publish_outcome", merge_between)
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output=""),
                  closure=lambda *a: None)
    assert r["phase"] == "delivered"
    on_disk = read_json(home / "work/releases" / f"{r['id']}.json")
    assert on_disk["review_pending"] is False
    assert on_disk["review"] == {"verdict": "OK"}


def test_promote_persists_signal_error_without_losing_a_merged_review(tmp_path, tree, monkeypatch):
    repo, home, old, sha = tree

    def fail_signal(home_, record):
        # Name the record by its id: the fixture also leaves the previous release on disk, and glob order is not stable.
        path = home_ / "work/releases" / f"{record['id']}.json"
        current = read_json(path)
        current.update(review_pending=False, review=dict(verdict="OK"))
        write_json(path, current)
        record["signal_error"] = "OSError: signal store down"
        return record

    monkeypatch.setattr(p, "publish_outcome", fail_signal)
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: None, probe=lambda *a, **k: dict(code=0, output=""),
                  closure=lambda *a: None)
    on_disk = read_json(home / "work/releases" / f"{r['id']}.json")
    assert on_disk["signal_error"] == "OSError: signal store down"
    assert on_disk["review_pending"] is False
    assert on_disk["review"] == {"verdict": "OK"}


def test_activate_restores_units_marker_when_sync_raises(tree,monkeypatch):
    # regression: sync --no-enable unlinks units-installed; a raising sync must not leave it absent
    repo,home,old,sha=tree
    marker=home/"units-installed"; marker.write_text("installed")
    from mishe_tauftauf import runtime_cli
    monkeypatch.setattr(p,"point",lambda h,s:None)
    monkeypatch.setattr(p,"current_link",lambda h:home/"current")
    def failing_sync(args,h,t):
        marker.unlink(); raise RuntimeError("sync failed")
    monkeypatch.setattr(runtime_cli,"run_units",failing_sync)
    with pytest.raises(RuntimeError):
        p.activate(home,repo,repo,sha)
    assert marker.read_text()=="installed"

def _activate_with_absent_marker(tree, monkeypatch, *, sync, trigger_enabled):
    repo, home, old, sha = tree
    marker = home / "units-installed"
    assert not marker.exists()
    from mishe_tauftauf import runtime_cli
    monkeypatch.setattr(p, "point", lambda h, s: None)
    monkeypatch.setattr(p, "current_link", lambda h: home / "current")
    monkeypatch.setattr(p, "_owned_trigger_enabled", lambda h: trigger_enabled)
    monkeypatch.setattr(p, "reload_units", lambda: None)
    monkeypatch.setattr(p, "ensure_dual_probe", lambda home: None)
    monkeypatch.setattr(runtime_cli, "run_units", sync)
    (home / "bin").mkdir(exist_ok=True)
    for name in ("mishe", "mishe-tauftauf"):
        wrapper = home / "bin" / name
        wrapper.write_text("x"); wrapper.chmod(0o755)
    from mishe_tauftauf.state_files import write_json
    write_json(home / "coordination-mode.json", {})
    return marker


def test_activate_restores_units_marker_before_enable_loop_and_probe(tree, monkeypatch):
    # regression (2026-12-17 23:30Z): a next-due-armed sample landing between sync's
    # marker unlink and the finally-restore read RED while a promotion was active.
    repo, home, old, sha = tree
    marker = home / "units-installed"; marker.write_text("installed")
    from mishe_tauftauf import runtime_cli
    from mishe_tauftauf.state_files import write_json
    seen = {}
    monkeypatch.setattr(p, "point", lambda h, s: None)
    monkeypatch.setattr(p, "current_link", lambda h: home / "current")
    monkeypatch.setattr(p, "config_paths", lambda h: [])
    monkeypatch.setattr(p, "reload_units", lambda: None)
    def sync(args, h, t):
        seen["preserve_marker"] = getattr(args, "preserve_marker", None)
        marker.unlink()          # what a no-enable sync does when it does not preserve
    monkeypatch.setattr(runtime_cli, "run_units", sync)
    def probe(h):
        seen["marker_at_probe"] = marker.exists()
        raise RuntimeError("stop at probe")
    monkeypatch.setattr(p, "ensure_dual_probe", probe)
    (home / "bin").mkdir(exist_ok=True)
    for name in ("mishe", "mishe-tauftauf"):
        w = home / "bin" / name; w.write_text("x"); w.chmod(0o755)
    write_json(home / "coordination-mode.json", {})
    with pytest.raises(RuntimeError, match="stop at probe"):
        p.activate(home, repo, repo, sha)
    assert seen == {"preserve_marker": True, "marker_at_probe": True}
    assert marker.read_text() == "installed"


def test_activate_rewrites_absent_marker_after_successful_sync_when_trigger_enabled(tree, monkeypatch):
    # regression (2026-12-13): the marker was already absent before the 09:03 promotion,
    # so the finally-restore latched "absent" and disarmed next-due timers plant-wide.
    # An enabled owned trigger after a successful sync proves the install claim.
    repo, home, old, sha = tree
    def ok_sync(args, h, t): pass
    marker = _activate_with_absent_marker(tree, monkeypatch, sync=ok_sync, trigger_enabled=True)
    p.activate(home, repo, repo, sha)
    assert marker.read_text() == p.MARKER_TEXT


def test_activate_keeps_absent_marker_when_no_trigger_enabled(tree, monkeypatch):
    repo, home, old, sha = tree
    def ok_sync(args, h, t): pass
    marker = _activate_with_absent_marker(tree, monkeypatch, sync=ok_sync, trigger_enabled=False)
    p.activate(home, repo, repo, sha)
    assert not marker.exists()


def test_activate_keeps_absent_marker_when_sync_raises(tree, monkeypatch):
    repo, home, old, sha = tree
    def failing_sync(args, h, t): raise RuntimeError("sync failed")
    marker = _activate_with_absent_marker(tree, monkeypatch, sync=failing_sync, trigger_enabled=True)
    with pytest.raises(RuntimeError):
        p.activate(home, repo, repo, sha)
    assert not marker.exists()


def test_activate_syncs_with_the_sites_bound_prefix(tree,monkeypatch):
    # activate() hardcoded prefix="mishe": a tgft-site promotion synced the main
    # plant's prefix (plant_lock refuses it, or worse, rewrites mishe-* units).
    # The sync must carry the prefix bound to this site in plant.json.
    repo,home,old,sha=tree
    (home/"plant.json").write_text('{"prefix": "tgft"}')
    from mishe_tauftauf import runtime_cli
    from mishe_tauftauf.state_files import write_json
    seen=[]
    monkeypatch.setattr(p,"point",lambda h,s:None)
    monkeypatch.setattr(p,"current_link",lambda h:home/"current")
    monkeypatch.setattr(runtime_cli,"run_units",lambda args,h,t: seen.append(args.prefix))
    monkeypatch.setattr(p,"reload_units",lambda:None)
    (home/"bin").mkdir(exist_ok=True)
    for name in ("mishe","mishe-tauftauf"):
        (home/"bin"/name).write_text("x")
        (home/"bin"/name).chmod(0o755)
    write_json(home/"coordination-mode.json",{})
    p.activate(home,repo,repo,sha)
    assert seen==["tgft"]

def test_activate_syncs_with_the_site_checkout_not_the_sha_repo(tree,monkeypatch,tmp_path):
    # tgft's pin is a main-repo commit but its units must name finest-tunes:
    # activate(repo=main, sync_repo=finest) syncs with finest as the unit repo
    # while materialize/classify keep using main.
    repo,home,old,sha=tree
    sync_repo=tmp_path/"finest"; sync_repo.mkdir()
    from mishe_tauftauf import runtime_cli
    seen=[]
    monkeypatch.setattr(p,"point",lambda h,s:None)
    monkeypatch.setattr(p,"current_link",lambda h:home/"current")
    monkeypatch.setattr(runtime_cli,"run_units",lambda args,h,t: seen.append(args))
    monkeypatch.setattr(p,"reload_units",lambda:None)
    (home/"bin").mkdir(exist_ok=True)
    for name in ("mishe","mishe-tauftauf"):
        (home/"bin"/name).write_text("x"); (home/"bin"/name).chmod(0o755)
    write_json(home/"coordination-mode.json",{})
    p.activate(home,repo,repo,sha,sync_repo=sync_repo)
    assert seen[0].repo==sync_repo
    # The sibling's duties manifest comes from its own checkout, not from main's
    # release tree (whose duties.json would render main's producers under tgft-*).
    assert seen[0].source_repo==sync_repo
    # Default: no sync_repo keeps the historical single-repo behaviour.
    seen.clear(); p.activate(home,repo,repo,sha)
    assert seen[0].repo==repo
    assert seen[0].source_repo==repo


def test_failing_line_skips_trailing_blanks_and_names_lowercase_error():
    # 2026-12-20 b22c20db: the cargo --locked output ended in blank lines and "error:" is
    # lowercase, so the promotion detail read "no reason recorded" instead of the cause.
    output = ("build of mishe-role-view failed (101):\n"
              "error: cannot update the lock file Cargo.lock because --locked was passed\n"
              "help: remove the --locked flag\n\n")
    assert "cannot update the lock file" in p.release_boundary.failing_line(output)


@pytest.mark.parametrize("latch_name", ["tripped", "emergency"])
def test_latched_guard_blocks_activation_before_any_effect(tree, monkeypatch, latch_name):
    # 2026-12-16: the guard tripped at 03:03:46; activation started at 03:05:12 anyway. Its
    # consumer unit is condition-skipped while latched, so the probe failed and so did the rollback.
    # Both latches the host guard can leave must stop activation before any effect.
    repo, home, old, sha = tree
    (home / latch_name).write_text('{"reason":"test","at":0}')
    monkeypatch.setattr(p, "CONTAINMENT_STATE", home)
    effects = []
    r = p.promote(home, repo, sha, check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda *a: effects.append(a),
                  probe=lambda *a, **k: dict(code=0, output="ok"), reviewer=lambda *a: None,
                  closure=lambda *a: None)
    assert effects == []
    assert r["phase"] == "delivery-busy"
    assert "latch" in r["failure"] and latch_name in r["failure"]


def test_legacy_sibling_release_rolls_back_to_its_own_existing_tree(tree, tmp_path):
    # A sibling pin hand-composed on 2026-12-16 has no .git; materialize refuses it because
    # git walks up to the sibling checkout and answers that repository's HEAD. Its own
    # bytes are still the exact previous running state rollback must point back to.
    repo, home, old, sha = tree
    site = tmp_path / "site"; site.mkdir()
    git(site, "init", "-q"); git(site, "config", "user.name", "t"); git(site, "config", "user.email", "t@e")
    (site / "f").write_text("site"); git(site, "add", "."); git(site, "commit", "-qm", "site")
    legacy = home / "releases" / old; legacy.mkdir(parents=True)
    (legacy / "src").mkdir()
    with pytest.raises(ValueError):
        p.materialize(home, repo, old)
    assert p._rollback_release(home, repo, old, sync_repo=site) == legacy
    # the pin mirror names the release directory's main sha, not the sibling repo's HEAD
    p.point(home, legacy)
    assert read_json(home / "health" / "runtime-release.json")["sha"] == old


def _finding_record(home, identity, sha, *, owner="docs", verdict="suspicious",
                    review_state="action-needed", reviewed_at=1_800_000_000.0):
    write_json(p.record_path(home, identity), {
        "id": identity, "sha": sha, "phase": "delivered", "owner": owner,
        "review_pending": False, "review_state": review_state, "reviewed_at": reviewed_at,
        "review": {"response": {"results": [{"verdict": verdict, "reason": "concrete defect"}]}},
    })


def test_reoffer_open_review_findings_reminds_owner_once_until_decided(tmp_path):
    """A finding's one-shot intention is consumed by a wake even without a decision;
    the work poll must re-arm a daily reminder until a disposition settles it."""
    from mishe_tauftauf import dispositions, intentions
    now = 1_800_100_000.0
    sha = "a" * 40
    _finding_record(tmp_path, "r1", sha)

    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now) == ["docs"]
    pending = {item["id"]: item for item in intentions.list_(tmp_path, "docs")}
    assert "review-findings" in pending
    assert pending["review-findings"]["due"] == now + p.REVIEW_FINDING_REOFFER_S
    assert sha[:12] in pending["review-findings"]["note"]

    # The pending reminder stops a second arm on the next poll.
    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now + 60) == []

    # A live decision settles the finding; the next poll clears the armed
    # reminder instead of letting it wake the owner for settled work.
    dispositions.set_disposition(tmp_path, "review-" + sha[:12], "known", "docs",
                                 "fixed downstream", ttl=3600, now=now)
    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now + 120) == []
    assert "review-findings" not in {item["id"] for item in intentions.list_(tmp_path, "docs")}


def test_reoffer_clears_a_stale_notice_but_keeps_a_reminder_with_one_open_finding(tmp_path):
    from mishe_tauftauf import dispositions, intentions
    now = 1_800_100_000.0
    decided, still_open = "d" * 40, "e" * 40
    _finding_record(tmp_path, "r1", decided)
    _finding_record(tmp_path, "r2", still_open)
    # The fresh merge notice for the decided finding was armed before its decision.
    intentions.add(tmp_path, "docs", "review-" + decided[:12],
                   note="Decide a concrete fix or revert", due=now + 3600)
    dispositions.set_disposition(tmp_path, "review-" + decided[:12], "known", "docs",
                                 "fixed downstream", ttl=3600, now=now)

    # r2 is still open, so a reminder is armed; the settled r1 notice must not survive.
    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now) == ["docs"]
    ids = {item["id"] for item in intentions.list_(tmp_path, "docs")}
    assert "review-" + decided[:12] not in ids
    assert "review-findings" in ids


def test_reoffer_skips_findings_that_allege_nothing_and_existing_notice(tmp_path):
    from mishe_tauftauf import intentions
    now = 1_800_100_000.0
    _finding_record(tmp_path, "r1", "b" * 40, verdict="unknown", owner="docs")
    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now) == []
    assert intentions.list_(tmp_path, "docs") == []

    # The fresh merge notice on review-<sha12> is already pending for that owner.
    _finding_record(tmp_path, "r2", "c" * 40, owner="health")
    intentions.add(tmp_path, "health", "review-" + "c" * 12,
                   note="Decide a concrete fix or revert", due=now + 3600)
    assert p.reoffer_open_review_findings(tmp_path, clock=lambda: now) == []


def _rust_delivery_repo(tmp_path):
    """A repo whose B commit edits mishe-records (path dep of mishe-role-view), plus a site installing A."""
    import hashlib
    repo = tmp_path / "rust-repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "test")
    git(repo, "config", "user.email", "t@example.org")

    def write(rel, text):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    write("rust/mishe-records/Cargo.toml", '[package]\nname = "mishe-records"\n')
    write("rust/mishe-records/src/lib.rs", "pub fn f() {}\n")
    write("rust/mishe-role-view/Cargo.toml",
          '[package]\nname = "mishe-role-view"\n'
          '[dependencies]\nmishe-records = { path = "../mishe-records" }\n')
    write("rust/mishe-role-view/src/main.rs", "fn main() {}\n")
    write("docs/page.md", "old\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "A")
    old = git(repo, "rev-parse", "HEAD")
    write("rust/mishe-records/src/lib.rs", "pub fn g() {}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "B")
    sha = git(repo, "rev-parse", "HEAD")
    home = tmp_path / "rust-home"
    home.mkdir()
    cache = tmp_path / "rust-cache"
    old_bytes = {}
    for binary, crate in (("mishe-records", "mishe-records"), ("mishe-role-view", "mishe-role-view")):
        body = b"\x7fELF-old-" + binary.encode()
        old_bytes[binary] = body
        bindir = home / "bin"
        bindir.mkdir(parents=True, exist_ok=True)
        (bindir / binary).write_bytes(body)
        (bindir / f"{binary}.install.json").write_text(json.dumps({
            "binary": binary, "sha256": hashlib.sha256(body).hexdigest(),
            "source_commit": old, "source_dirty": False}))
        built = cache / crate / "release" / binary
        built.parent.mkdir(parents=True, exist_ok=True)
        built.write_bytes(b"\x7fELF-new-" + binary.encode())
    return repo, home, old, sha, cache, old_bytes


def _promote_rust(tree_args, **overrides):
    repo, home, old, sha, cache, old_bytes = tree_args
    kwargs = dict(check=[sys.executable, "-c", "assert True"], observe=["probe"],
                  previous=old, activate=lambda source, target: None,
                  probe=lambda argv, **kw: {"code": 0, "output": "ok"},
                  reviewer=lambda *a: None, closure=lambda *a: None)
    kwargs.update(overrides)
    return p.promote(home, repo, sha, **kwargs)


def test_promotion_refreshes_drifted_rust_installs_and_revert_restores_them(tmp_path, monkeypatch):
    tree_args = _rust_delivery_repo(tmp_path)
    repo, home, old, sha, cache, old_bytes = tree_args
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(cache))
    monkeypatch.setattr(p, "config_paths", lambda *a: [])
    monkeypatch.setattr(p, "reload_units", lambda: None)
    monkeypatch.setattr(p, "run", lambda *a, **k: {"code": 0, "output": "restored"})
    monkeypatch.setattr(p.boundary, "invoke_arm_consumer", lambda *a: {"result": "success"})
    p.materialize(home, repo, old)

    r = _promote_rust(tree_args)
    assert r["phase"] == "delivered"
    assert {e["binary"] for e in r["binaries_refreshed"]} == {"mishe-records", "mishe-role-view"}
    for binary in ("mishe-records", "mishe-role-view"):
        assert (home / "bin" / binary).read_bytes() == b"\x7fELF-new-" + binary.encode()
        record = json.loads((home / "bin" / f"{binary}.install.json").read_text())
        assert record["source_commit"] == sha and record["installed_by"] == "release promote"
        assert r["provenance"][binary]["source"] == "release"

    reverted = p.revert(home, r["id"])
    assert reverted["phase"] == "reverted"
    for binary in ("mishe-records", "mishe-role-view"):
        assert (home / "bin" / binary).read_bytes() == old_bytes[binary]
        assert json.loads((home / "bin" / f"{binary}.install.json").read_text())["source_commit"] == old

    # Reapply the same sha: the refresh runs again and records the new source.
    again = _promote_rust(tree_args)
    assert again["phase"] == "delivered"
    for binary in ("mishe-records", "mishe-role-view"):
        assert json.loads((home / "bin" / f"{binary}.install.json").read_text())["source_commit"] == sha


def test_failed_observe_restores_refreshed_rust_binaries(tmp_path, monkeypatch):
    tree_args = _rust_delivery_repo(tmp_path)
    repo, home, old, sha, cache, old_bytes = tree_args
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(cache))
    pins = [old]

    def activate(source, target):
        pins[0] = target
        return None

    def probe(argv, **kw):
        return {"code": 0 if pins[0] == old else 1, "output": pins[0]}

    r = _promote_rust(tree_args, activate=activate, probe=probe)
    assert r["phase"] == "rolled-back"
    assert pins[0] == old
    for binary in ("mishe-records", "mishe-role-view"):
        assert (home / "bin" / binary).read_bytes() == old_bytes[binary]
        assert json.loads((home / "bin" / f"{binary}.install.json").read_text())["source_commit"] == old


def test_revert_refuses_refreshed_binary_changed_after_promotion(tmp_path, monkeypatch):
    tree_args = _rust_delivery_repo(tmp_path)
    repo, home, old, sha, cache, old_bytes = tree_args
    monkeypatch.setenv("MISHE_BUILD_CACHE", str(cache))
    monkeypatch.setattr(p, "config_paths", lambda *a: [])
    monkeypatch.setattr(p, "run", lambda *a, **k: {"code": 0, "output": "restored"})
    monkeypatch.setattr(p.boundary, "invoke_arm_consumer", lambda *a: {"result": "success"})
    r = _promote_rust(tree_args)
    assert r["phase"] == "delivered"
    (home / "bin" / "mishe-role-view").write_bytes(b"\x7fELF-changed")

    with pytest.raises(ValueError, match="changed since promotion"):
        p.revert(home, r["id"])
    assert read_json(p.record_path(home, r["id"]))["phase"] == "delivered"
    assert (home / "bin" / "mishe-role-view").read_bytes() == b"\x7fELF-changed"


def test_host_check_wait_clamps_absent_skewed_and_gap():
    """The host-wide delivery-check spacing: wait only up to one spacing interval.

    2027-01-01 14:22-15:14Z: four sibling plants' deliveries ran back-to-back (gaps
    39/10/105 s), each checking the whole suite at a ~2.3G peak on the 16G memory.high.
    """
    assert p.host_check_wait(None, 1000.0, 300.0) == 0.0
    assert p.host_check_wait(900.0, 1000.0, 300.0) == 200.0
    assert p.host_check_wait(600.0, 1000.0, 300.0) == 0.0
    assert p.host_check_wait(5000.0, 1000.0, 300.0) == 300.0, "a future stamp is capped at one spacing"


def test_host_check_slot_spaces_and_stamps_the_next_check(tmp_path, monkeypatch):
    slot = tmp_path / "slot"
    monkeypatch.setenv("MISHE_DELIVERY_CHECK_SLOT_DIR", str(slot))
    sleeps = []
    clock = {"t": 1000.0}
    monkeypatch.setattr(p.time, "time", lambda: clock["t"])
    monkeypatch.setattr(p.time, "sleep", lambda s: sleeps.append(s))
    with p.host_delivery_check_slot(spacing=300.0):
        pass
    assert (slot / "delivery-check.last").read_text().strip() == "1000.000"
    clock["t"] = 1100.0
    with p.host_delivery_check_slot(spacing=300.0):
        pass
    assert sleeps == [200.0], "a check starting 100 s after the previous ended waits out the spacing"
    assert (slot / "delivery-check.last").read_text().strip() == "1100.000"


def test_host_check_slot_holds_an_exclusive_lock_through_the_check(tmp_path, monkeypatch):
    import fcntl
    slot = tmp_path / "slot"
    monkeypatch.setenv("MISHE_DELIVERY_CHECK_SLOT_DIR", str(slot))
    with p.host_delivery_check_slot(spacing=0.0):
        handle = (slot / "delivery-check.lock").open("a+")
        try:
            with pytest.raises(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            handle.close()


def test_host_check_slot_stamps_end_even_when_the_check_fails(tmp_path, monkeypatch):
    slot = tmp_path / "slot"
    monkeypatch.setenv("MISHE_DELIVERY_CHECK_SLOT_DIR", str(slot))
    monkeypatch.setattr(p.time, "time", lambda: 2000.0)
    with pytest.raises(ValueError):
        with p.host_delivery_check_slot(spacing=300.0):
            raise ValueError("check failed")
    assert (slot / "delivery-check.last").read_text().strip() == "2000.000"


def test_host_check_slot_can_be_disabled_for_tests(monkeypatch, tmp_path):
    monkeypatch.setenv("MISHE_DELIVERY_CHECK_SLOT_DIR", "off")
    with p.host_delivery_check_slot(spacing=300.0):
        pass
    assert not list(tmp_path.iterdir())

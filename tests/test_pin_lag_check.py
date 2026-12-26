"""checks/pin-lag.py: the newest run log's stage and failure are the run's own outcome, not the wrapper's legend.

A promote that is still running has no record in its (empty, until return) wrapper log, so the
check must read the live ``work/releases`` record it has already written rather than report
"unknown" while a delivery is actively working.
"""
import importlib.util
import subprocess
import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pin_lag', REPO / 'checks/pin-lag.py')
lag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lag)

PROMOTE_LEGEND = ('[promote exit 3: legend — 0 delivered, 2 could not start, '
                  '3 not delivered (check failed or rolled back; see work/releases), 6 inside a wake]')
DELIVER_LEGEND = ('[deliver.sh exit 2: 0 verified-or-nothing-to-do, 2 retarget/check failed, '
                  '3 review not clear, 4 dispatch lock busy, 5 apply/verify did not deliver, 6 inside a wake]')


def record(phase, sha='b0cec3c75de7ade970827bb19ef671e0cd7257cc'):
    return json.dumps({'version': 1, 'phase': phase, 'sha': sha, 'activated': False}) + '\n'


def write_live_record(home, phase, *, created_at, sha='180073379418e235ecede094a69f34a8df4c6a66', pid=None):
    root = home / 'work' / 'releases'
    root.mkdir(parents=True, exist_ok=True)
    rec = {'version': 1, 'id': f'{sha}-{int(created_at)}', 'phase': phase, 'sha': sha, 'created_at': created_at}
    # Default to this test process: a RUNNING record whose pid is alive is in flight;
    # the fake shas below have no process, so promote_is_live would (correctly) say dead.
    rec['pid'] = os.getpid() if pid is None else pid
    (root / f'{sha}-{int(created_at)}.json').write_text(json.dumps(rec))
    return root / f'{sha}-{int(created_at)}.json'


def log_at(path, text, *, mtime):
    path.write_text(text)
    os.utime(path, (mtime, mtime))
    return path


def test_a_check_failed_promote_reports_the_record_phase_not_the_legend(tmp_path):
    log = tmp_path / 'deliver-run-1.log'
    log.write_text(record('check-failed') + PROMOTE_LEGEND + '\n')
    assert lag.last_stage_and_failure(tmp_path, log) == ('check', 'check failed (b0cec3c7)')


def test_a_delivered_promote_has_no_failure(tmp_path):
    log = tmp_path / 'deliver-run-2.log'
    log.write_text(record('delivered') + '[promote exit 0: legend — 0 delivered, 6 inside a wake]\n')
    assert lag.last_stage_and_failure(tmp_path, log) == ('verify', '')


def test_a_rolled_back_promote_names_the_rollback(tmp_path):
    log = tmp_path / 'deliver-run-3.log'
    log.write_text(record('rolled-back', sha='5d608cd9779fadd1f425852eca74fd45588d1f11') + PROMOTE_LEGEND + '\n')
    assert lag.last_stage_and_failure(tmp_path, log) == ('verify', 'observation failed, rolled back (5d608cd9)')


def test_a_still_running_promote_reports_the_live_record_phase(tmp_path):
    log = log_at(tmp_path / 'deliver-run-4.log', '', mtime=1_000.0)
    write_live_record(tmp_path, 'waiting-for-wakes', created_at=1_010.0)
    assert lag.last_stage_and_failure(tmp_path, log) == ('activate', '')


def test_a_still_running_promote_with_no_record_is_unknown(tmp_path):
    log = log_at(tmp_path / 'deliver-run-4b.log', '', mtime=1_000.0)
    assert lag.last_stage_and_failure(tmp_path, log) == ('unknown', '')


def test_an_older_record_is_not_attributed_to_the_current_run(tmp_path):
    log = log_at(tmp_path / 'deliver-run-4c.log', '', mtime=2_000.0)
    write_live_record(tmp_path, 'check-failed', created_at=1_000.0)
    assert lag.last_stage_and_failure(tmp_path, log) == ('unknown', '')


def test_the_legend_alone_is_never_a_failure(tmp_path):
    log = tmp_path / 'deliver-run-5.log'
    log.write_text(DELIVER_LEGEND + '\n')
    assert lag.last_stage_and_failure(tmp_path, log) == ('unknown', '')


def test_a_legacy_log_still_scans_its_own_lines(tmp_path):
    log = tmp_path / 'deliver-run-6.log'
    log.write_text('check started\nverify exit 5')  # no JSON record: the retired deliver.sh path
    assert lag.last_stage_and_failure(tmp_path, log) == ('verify', 'verify exit 5')



def test_newest_record_orders_by_the_name_stamp_and_skips_phaseless_records(tmp_path):
    # Names carry created_at, so the newest record is found without parsing the rest. The
    # newest file (a review observation) has no phase: the next one by name stamp is the answer,
    # even though an older record has a later mtime.
    root = tmp_path / 'work' / 'releases'
    root.mkdir(parents=True)
    older = {'phase': 'delivered', 'sha': 'a' * 40, 'created_at': 1000.0}
    newer = {'phase': 'checking', 'sha': 'b' * 40, 'created_at': 2000.0}
    observation = {'kind': 'review-observation', 'observed_at': 3000.0}
    (root / f"{'a' * 40}-1000000000000000000.json").write_text(json.dumps(older))
    (root / f"{'b' * 40}-2000000000000000000.json").write_text(json.dumps(newer))
    (root / f"mishe-release-review-observation-{'c' * 12}-3000000000000000000.json").write_text(json.dumps(observation))
    os.utime(root / f"{'a' * 40}-1000000000000000000.json", (9_000_000_000, 9_000_000_000))
    assert lag.newest_record(tmp_path)['sha'] == 'b' * 40
    # A record with no stamp in its name still counts, ordered by mtime.
    (root / 'legacy.json').write_text(json.dumps({'phase': 'rolled-back', 'sha': 'd' * 40}))
    os.utime(root / 'legacy.json', (9_500_000_000, 9_500_000_000))
    assert lag.newest_record(tmp_path)['sha'] == 'd' * 40
    # An unreadable newest file is skipped, not fatal.
    (root / f"{'e' * 40}-9900000000000000000.json").write_text('{not json')
    assert lag.newest_record(tmp_path)['sha'] == 'd' * 40

# --- evaluate(): a promotion in flight is progress, not a lagging pin -------------------------
#
# Measured promotion durations (duties.json note): 20.9, 28.4, 35.8, 47.9 and 58.9 min. The oldest
# unreleased commit therefore passes --green-age (60 min) while a perfectly healthy promote is
# still checking, so the age alone cannot decide. The check must see the live run instead.

NOW = 1_794_900_000.0


def make_repo(tmp_path, commit_times):
    """A real clone under tmp_path with one commit per timestamp; returns (repo, home, shas)."""
    repo = tmp_path / 'repo'
    repo.mkdir()
    base = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)

    def run(*args, env=None):
        return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True,
                              env=env if env is not None else base)
    run('init', '-q', '-b', 'main')
    run('config', 'user.name', 'Pin Lag Test')
    run('config', 'user.email', 'pin-lag@example.invalid')
    shas = []
    for i, ts in enumerate(commit_times):
        (repo / f'file{i}').write_text(str(i))
        run('add', '-A')
        stamp = f'{int(ts)} +0000'
        run('commit', '-m', f'commit {i}', env=dict(base, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp))
        shas.append(run('rev-parse', 'HEAD').stdout.strip())
    home = repo / '.mishe-tauftauf'
    (home / 'runtime').mkdir(parents=True)
    return repo, home, shas


def pin_to(home, sha):
    link = home / 'runtime' / 'current'
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(Path('..', '..', 'releases', sha))


def test_a_promotion_in_flight_reads_green_and_names_its_stage(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])  # 30 min lag: past green, inside red
    pin_to(home, shas[0])
    write_live_record(home, 'checking', created_at=NOW - 60, sha=shas[1])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 0, detail
    assert any(ln.startswith(f'delivery in flight: check for {shas[1][:8]}') for ln in detail), detail


def test_a_lag_with_no_promotion_in_flight_is_amber(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('delivery in flight' in ln for ln in detail) is False, detail


def cadence_detail(home, text, *, mtime, max_age=600):
    root = home / 'signals'
    root.mkdir(parents=True, exist_ok=True)
    path = root / 'delivery-cadence.detail'
    log_at(path, text, mtime=mtime)
    (root / 'registry.json').write_text(json.dumps({'delivery-cadence': {'max_age': max_age}}))
    return path


def test_a_waiting_lag_quotes_the_cadence_decision_that_is_holding_it(tmp_path):
    # 2026-12-19 00:54-01:17Z: twelve cadence ticks skipped on a pending wake replay while the
    # stage line named a run that had already finished. A waiting lag must name the gate.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    cadence_detail(home, '[01:17:30] wake replay backlog still draining (1 wake replay(s) pending '
                         '(pub; oldest 2823s)): skip until wakes replay\n', mtime=NOW - 120)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any(ln.startswith('cadence last decision 2 min ago: wake replay backlog still draining')
               for ln in detail), detail


def test_a_stale_cadence_decision_is_not_quoted(tmp_path):
    # A cadence that stopped leaves its detail behind; quoting it would hide the stopped producer.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    cadence_detail(home, '[01:17:30] wake replay backlog still draining\n', mtime=NOW - 3600)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('cadence last decision' in ln for ln in detail) is False, detail


def test_a_stale_stage_line_names_the_age_of_its_run(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    delivery = home / 'operator' / 'plans' / 'moving-pin-20261105' / 'delivery'
    delivery.mkdir(parents=True)
    log_at(delivery / 'deliver-run-003154.log', record('delivered'), mtime=NOW - 960)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert 'last delivery stage: verify (run started 16 min ago)' in detail, detail


def test_a_promotion_in_flight_past_red_age_still_reads_red(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 20000, NOW - 19000])  # 5.3 h lag
    pin_to(home, shas[0])
    write_live_record(home, 'applying', created_at=NOW - 60, sha=shas[1])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 2, detail


def test_a_duplicate_promotion_of_the_pin_does_not_mask_the_lag(tmp_path):
    # 2026-12-15 10:17Z: a second promotion of 922310a6 (already the pin) sat in
    # activating while HEAD had moved 5 commits past it. The ancestor gate let it
    # read GREEN "delivery in flight" for a lag it cannot explain; the lag AMBERs.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    write_live_record(home, 'activating', created_at=NOW - 60, sha=shas[0])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('delivery in flight' in ln for ln in detail) is False, detail

def test_a_stale_live_record_does_not_mask_the_lag(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    write_live_record(home, 'checking', created_at=NOW - 40000, sha=shas[1])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail


def test_a_record_naming_a_commit_outside_this_clone_is_not_in_flight(tmp_path):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    write_live_record(home, 'checking', created_at=NOW - 60, sha='f' * 40)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail


def test_a_delivery_busy_record_does_not_mask_the_lag(tmp_path):
    # A promote that never started writes delivery-busy and raises. Counting that as live made a
    # stalled delivery read GREEN "delivery in flight" for up to red_age while nothing ran.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    write_live_record(home, 'delivery-busy', created_at=NOW - 60, sha=shas[1])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('delivery in flight' in ln for ln in detail) is False, detail


def test_in_flight_ignores_a_terminal_phase(tmp_path):
    write_live_record(tmp_path, 'delivered', created_at=1000.0)
    assert lag.in_flight(tmp_path, 1100.0) is None


def test_in_flight_ignores_a_delivery_busy_record(tmp_path):
    write_live_record(tmp_path, 'delivery-busy', created_at=1000.0)
    assert lag.in_flight(tmp_path, 1100.0) is None


def test_a_check_mutated_record_names_the_failure_and_is_not_in_flight(tmp_path):
    write_live_record(tmp_path, 'check-mutated-source', created_at=1000.0)
    assert lag.in_flight(tmp_path, 1100.0) is None
    stage, failure = lag.record_stage_and_failure({'phase': 'check-mutated-source', 'sha': 'b' * 40})
    assert stage == 'check' and failure == 'committed source changed during checks (bbbbbbbb)'

def test_a_timed_out_check_names_the_timeout_not_just_a_failure():
    # 2026-12-16 d155da07: the check hung 1500 s in device_sleep_pattern; the failure
    # line said only "check failed", so a reader could not tell a hang from a red test.
    stage, failure = lag.record_stage_and_failure(
        {'phase': 'check-failed', 'sha': 'b' * 40, 'check': {'timed_out': True, 'timeout_s': 1500}})
    assert stage == 'check'
    assert failure == 'check timed out after 1500 s (bbbbbbbb)'


def test_a_failed_check_without_a_timeout_keeps_the_plain_failure():
    stage, failure = lag.record_stage_and_failure(
        {'phase': 'check-failed', 'sha': 'b' * 40, 'check': {'timed_out': False, 'code': 1}})
    assert stage == 'check' and failure == 'check failed (bbbbbbbb)'


def test_in_flight_names_the_stage_of_a_live_record(tmp_path):
    write_live_record(tmp_path, 'waiting-for-wakes', created_at=1000.0, sha='a' * 40)
    assert lag.in_flight(tmp_path, 1100.0) == ('activate', 'a' * 40)


def test_a_dead_orphan_record_does_not_mask_the_lag(tmp_path):
    # 2026-12-14 ca31eafa: a superseded retry sat in waiting-for-wakes with its process
    # dead while the delivered promotion moved the pin. Age trust read GREEN for up to
    # red_age; a definitely-dead pid must make the record not-in-flight, so the lag AMBERs.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    dead = subprocess.Popen(['true'])
    dead.wait()
    write_live_record(home, 'waiting-for-wakes', created_at=NOW - 60, sha='c' * 40, pid=dead.pid)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('delivery in flight' in ln for ln in detail) is False, detail
    assert lag.in_flight(home, NOW, red_age=10800) is None


def test_an_untellable_promotion_still_trusts_the_age_bound(tmp_path, monkeypatch):
    # promote_is_live None (no pid and no process table to read) must not invent a death:
    # the young RUNNING record still counts as in flight, as before.
    write_live_record(tmp_path, 'waiting-for-wakes', created_at=1000.0, sha='a' * 40)
    monkeypatch.setattr(lag, 'promote_is_live', lambda record: None)
    assert lag.in_flight(tmp_path, 1100.0) == ('activate', 'a' * 40)


def test_a_record_from_before_this_boot_is_dead(tmp_path, monkeypatch):
    # 2026-12-14: the 12:09Z reboot killed the 10:12Z promotion of 7579065b; its record
    # stayed "checking" for 3 h. The record predates this boot, so no process can hold it.
    uptime = tmp_path / 'uptime'
    uptime.write_text('600.00 100.00\n')
    rec = {'sha': 'a' * 40, 'phase': 'checking', 'created_at': 1_000.0}
    assert lag.predates_boot(1_000.0, now=2_000.0, uptime_path=uptime) is True
    assert lag.predates_boot(1_500.0, now=2_000.0, uptime_path=uptime) is False
    monkeypatch.setattr(lag, 'predates_boot', lambda created: True)
    assert lag.promote_is_live(rec) is False, 'a pre-boot record is dead before any process probe'


def test_an_untellable_boot_age_never_invents_a_death(tmp_path):
    # A missing or malformed uptime is not evidence of a reboot: the age bound still decides.
    missing = tmp_path / 'no-uptime'
    assert lag.predates_boot(1_000.0, now=2_000.0, uptime_path=missing) is False
    bad = tmp_path / 'bad-uptime'
    bad.write_text('not a number\n')
    assert lag.predates_boot(1_000.0, now=2_000.0, uptime_path=bad) is False


def test_a_plant_pinned_from_another_clone_measures_that_clone(tmp_path):
    # tgft: pin is a main-repo commit, site home sits in the finest-tunes clone.
    # Reading lag in home.parent only ever returned UNKNOWN ("pin is not a commit
    # in this clone"); the pin worktree's common dir names the clone to read.
    (tmp_path / "main-side").mkdir(parents=True, exist_ok=True)
    main_repo, _, shas = make_repo(tmp_path / "main-side", [NOW - 3000, NOW - 1800])
    site = tmp_path / "finest"
    site.mkdir()
    subprocess.run(["git", "-C", str(site), "init", "-q", "-b", "main"], check=True)
    home = site / ".mishe-tauftauf"
    (home / "runtime").mkdir(parents=True)
    release = tmp_path / "releases" / shas[0]
    release.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(main_repo), "worktree", "add", "-q", "--detach", str(release), shas[0]], check=True)
    link = home / "runtime" / "current"
    link.symlink_to(release)
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any("is not a commit in this clone" not in ln for ln in detail), detail
    assert any(f"pin {shas[0][:8]} trails HEAD" in ln for ln in detail), detail


# --- evaluate(): a sibling plant's promotion holds the shared host -----------------------------
#
# All plants share one user manager; the cadence skips while any plant's delivery unit runs
# (2026-12-12 double-suite PSI). Measured 2026-12-13: tgft's check stage for 4185ef06 held
# main's cadence ("admission held: skip") while main pin-lag AMBERed at 63 min with no
# main record — a false wake for a legitimate wait.

def test_a_sibling_promotion_in_flight_reads_green(tmp_path, monkeypatch):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    sibling = tmp_path / "other-site"
    write_live_record(sibling, 'checking', created_at=NOW - 600, sha=shas[1])
    monkeypatch.setattr(lag, "sibling_homes", lambda: [sibling])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 0, detail
    assert any(ln.startswith(f'delivery in flight: check for {shas[1][:8]} (sibling plant)') for ln in detail), detail


def test_a_sibling_record_outside_this_clone_does_not_mask_the_lag(tmp_path, monkeypatch):
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    sibling = tmp_path / "other-site"
    write_live_record(sibling, 'checking', created_at=NOW - 600, sha='f' * 40)
    monkeypatch.setattr(lag, "sibling_homes", lambda: [sibling])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 1, detail
    assert any('delivery in flight' in ln for ln in detail) is False, detail


def test_no_sibling_unit_means_no_sibling_flight(monkeypatch):
    monkeypatch.setattr(lag, "sibling_homes", lambda: [])
    assert lag.sibling_in_flight(Path('/nonexistent'), NOW) is None


def test_a_sibling_in_flight_reports_the_siblings_last_timeout(tmp_path, monkeypatch):
    # 2026-12-26: bssh's check timed out twice at 1500 s; main pin-lag read GREEN
    # "delivery in flight (sibling plant)" but said "last failure: none" from main's
    # own log, so the stalled sibling evidence was invisible in the waiting detail.
    _, home, shas = make_repo(tmp_path, [NOW - 3000, NOW - 1800])
    pin_to(home, shas[0])
    sibling = tmp_path / "other-site"
    write_live_record(sibling, 'checking', created_at=NOW - 600, sha=shas[1])
    logs = sibling / "operator" / "delivery"
    logs.mkdir(parents=True)
    timed_out = json.dumps({'version': 1, 'phase': 'check-failed', 'sha': shas[1],
                            'check': {'timed_out': True, 'timeout_s': 1500}})
    (logs / "deliver-run-1.log").write_text(timed_out + PROMOTE_LEGEND + "\n")
    monkeypatch.setattr(lag, "sibling_homes", lambda: [sibling])
    code, detail = lag.evaluate(home, NOW, green_age=600, red_age=10800)
    assert code == 0, detail
    assert f"sibling last failure: check timed out after 1500 s ({shas[1][:8]})" in detail, detail

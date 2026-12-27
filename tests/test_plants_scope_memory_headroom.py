"""plants-scope-memory-headroom reads the live tmux server's cgroup, not one fixed unit name."""
import importlib.util
import subprocess
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "checks" / "plants-scope-memory-headroom.py"
spec = importlib.util.spec_from_file_location("plants_scope_memory_headroom", CHECK)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

MIB = 1024 * 1024
CGROUP = "/user.slice/user-1000.slice/user@1000.service/mishe.slice/mishe-plants.slice/run-u1.scope"


def fake_tmux(answers, sessions=None):
    """tmux runner: socket -> (pid text, returncode); `display` answers the pid,
    `list-sessions` answers `sessions[socket]` (default: just `plants` on the
    default socket). An unknown socket has no server."""
    sessions = sessions or {}
    def run(args, socket):
        if args and args[0] == "list-sessions":
            text = sessions.get(socket, "plants\n" if socket == mod.default_socket() else "")
            return subprocess.CompletedProcess(args, 0 if text else 1, stdout=text, stderr="")
        text, code = answers.get(socket, ("", 1))
        return subprocess.CompletedProcess(args, code, stdout=text, stderr="")
    return run


def fake_read(files):
    def read(path):
        if path not in files:
            raise FileNotFoundError(path)
        return files[path]
    return read


def files(cgroup=CGROUP, cap=1024 * MIB, peak=100 * MIB, current=10 * MIB):
    base = f"/sys/fs/cgroup{cgroup}"
    return {
        "/proc/4242/cgroup": f"0::{cgroup}\n",
        f"{base}/memory.max": f"{cap if cap is not None else 'max'}\n",
        f"{base}/memory.peak": f"{peak}\n",
        f"{base}/memory.current": f"{current}\n",
    }


def main(argv=(), *, tmux, read):
    return mod.main(["--pid", "4242", *argv], run_tmux=tmux, read_file=read)


def test_below_ratio_is_green(capsys):
    assert main(tmux=fake_tmux({}), read=fake_read(files())) == 0
    out = capsys.readouterr().out
    assert "GREEN" in out and CGROUP in out and "pid 4242" in out


def test_spent_peak_is_green_and_keeps_its_evidence(capsys):
    # 2026-12-10 live reading: peak 1024M/1024M, current 66M, anon 52M, no OOM kill.
    # memory.peak never falls, so a peak alone must not keep the alarm RED forever.
    base = f"/sys/fs/cgroup{CGROUP}"
    readings = files(peak=1024 * MIB, current=66 * MIB, cap=1024 * MIB)
    readings[f"{base}/memory.events"] = "max 6619\noom 0\noom_kill 0\n"
    readings[f"{base}/memory.stat"] = f"anon {52 * MIB}\n"
    assert mod.main(["--pid", "4242"], run_tmux=fake_tmux({}), read_file=fake_read(readings)) == 0
    out = capsys.readouterr().out
    assert "GREEN" in out and "peak 1024M of memory.max 1024M (100%)" in out
    assert "6619 cap-reclaim event(s)" in out and "no OOM kill" in out


def test_current_at_ratio_is_red_even_below_peak():
    # A live squeeze is RED on what is in use now, not on the lifetime peak.
    code, line = mod.evaluate(1, CGROUP, {"memory.current": "95", "memory.max": "100", "memory.peak": "100"}, 0.9)
    assert code == 2 and "current at or above 90% of its cap now" in line


def test_exactly_at_ratio_now_is_red():
    code, _ = mod.evaluate(1, CGROUP, {"memory.current": "90", "memory.max": "100", "memory.peak": "90"}, 0.9)
    assert code == 2

def test_peak_at_observed_level_with_live_squeeze_is_red(capsys):
    # 2026-12-06 04:52Z reading: peak 521744384 B against a 512 MiB cap, current still at it.
    f = files(cap=536870912, peak=521744384, current=500 * MIB)
    assert main(tmux=fake_tmux({}), read=fake_read(f)) == 2
    out = capsys.readouterr().out
    assert "RED" in out and "97%" in out


def test_unlimited_cap_is_unknown_and_names_the_cgroup():
    # The live outer server on 2026-12-08 sat in plant-mishe-ui.service with memory.max 'max'.
    code, line = mod.evaluate(3894204, "/app.slice/plant-mishe-ui.service",
                              {"memory.current": "1", "memory.max": "max", "memory.peak": "1"}, 0.9)
    assert code == 3 and "UNKNOWN" in line and "plant-mishe-ui.service" in line and "no memory cap" in line


def test_nearest_cap_walks_to_the_bounded_ancestor():
    # 2026-12-08 live shape: the server's own cgroup and every ancestor to the root are 'max',
    # so an explicit slice cap above them is the only bound the reading can find.
    f = {
        "/sys/fs/cgroup/a/b/c/memory.max": "max\n",
        "/sys/fs/cgroup/a/b/memory.max": "max\n",
        "/sys/fs/cgroup/a/memory.max": "18253611008\n",
    }
    assert mod.nearest_cap("/a/b/c", fake_read(f)) == ("/a", 18253611008)
    assert mod.nearest_cap("/a/b/c", fake_read({})) == ("/a/b/c", None)


def test_uncapped_cgroup_names_its_bounded_ancestor_instead_of_claiming_unbounded():
    code, line = mod.evaluate(3894204, "/app.slice/plant-mishe-ui.service",
                              {"memory.current": "1", "memory.max": "max", "memory.peak": "1"}, 0.9,
                              ("/mishe.slice/mishe-plants.slice", 18253611008))
    assert code == 3 and "no memory cap of its own" in line and "mishe-plants.slice" in line
    assert "17408M" in line


def test_missing_proc_cgroup_is_unknown_not_green(capsys):
    f = files()
    del f["/proc/4242/cgroup"]
    assert main(tmux=fake_tmux({}), read=fake_read(f)) == 3
    assert "UNKNOWN cgroup of pid 4242 unreadable" in capsys.readouterr().out


def test_missing_memory_file_is_unknown(capsys):
    f = files()
    del f[f"/sys/fs/cgroup{CGROUP}/memory.peak"]
    assert main(tmux=fake_tmux({}), read=fake_read(f)) == 3
    assert "UNKNOWN cgroup of pid 4242 unreadable" in capsys.readouterr().out


def test_no_server_answering_is_unknown_not_green(capsys):
    assert mod.main([], run_tmux=fake_tmux({}), read_file=fake_read({})) == 3
    assert "UNKNOWN no tmux server answers" in capsys.readouterr().err


def test_server_pids_lists_outer_then_inner_and_skips_silent_sockets():
    outer, inner = mod.default_socket(), mod.inner_socket()
    assert mod.server_pids(fake_tmux({outer: ("111", 0), inner: ("222", 0)})) == [(111, outer), (222, inner)]
    assert mod.server_pids(fake_tmux({inner: ("222", 0)})) == [(222, inner)]
    assert mod.server_pids(fake_tmux({})) == []


def test_default_socket_without_plants_session_is_not_a_plants_server():
    # 2026-12-16 live shape: a human login's `tmux new -t op` server answers on the
    # default socket (pid 74923, session-116.scope, memory.max 'max') while the
    # scoped inner server is healthy. Judging the login server kept this UNKNOWN.
    outer, inner = mod.default_socket(), mod.inner_socket()
    tmux = fake_tmux({outer: ("74923", 0), inner: ("222", 0)},
                     sessions={outer: "op-0\n"})
    assert mod.server_pids(tmux) == [(222, inner)]
    tmux = fake_tmux({outer: ("74923", 0)}, sessions={outer: "op-0\n"})
    assert mod.server_pids(tmux) == []


def test_default_socket_holding_plants_beside_foreign_sessions_is_judged():
    outer = mod.default_socket()
    tmux = fake_tmux({outer: ("111", 0)}, sessions={outer: "plants\nop-0\n"})
    assert mod.server_pids(tmux) == [(111, outer)]

def test_combine_keeps_the_worst_reading_and_names_every_server():
    green = (0, "GREEN pid 2 in /a: below 90%")
    unknown = (3, "UNKNOWN pid 1 in /b has no memory cap")
    red = (2, "RED pid 3 in /c: at or above 90%")
    assert mod.combine([green, unknown]) == (3, "GREEN pid 2 in /a: below 90%; UNKNOWN pid 1 in /b has no memory cap")
    assert mod.combine([unknown, red, green])[0] == 2


def test_both_servers_are_read_and_the_uncapped_one_is_reported(capsys):
    # 2026-12-08 live shape: the outer server is uncapped in plant-mishe-ui.service, the inner one bounded.
    outer, inner = mod.default_socket(), mod.inner_socket()
    tmux = fake_tmux({outer: ("111", 0), inner: ("222", 0)})
    f = {
        "/proc/111/cgroup": "0::/app.slice/plant-mishe-ui.service\n",
        "/sys/fs/cgroup/app.slice/plant-mishe-ui.service/memory.max": "max\n",
        "/sys/fs/cgroup/app.slice/plant-mishe-ui.service/memory.peak": "1000\n",
        "/sys/fs/cgroup/app.slice/plant-mishe-ui.service/memory.current": "10\n",
        "/proc/222/cgroup": f"0::{CGROUP}\n",
        f"/sys/fs/cgroup{CGROUP}/memory.max": f"{1024 * MIB}\n",
        f"/sys/fs/cgroup{CGROUP}/memory.peak": f"{100 * MIB}\n",
        f"/sys/fs/cgroup{CGROUP}/memory.current": f"{10 * MIB}\n",
    }
    assert mod.main([], run_tmux=tmux, read_file=fake_read(f)) == 3
    out = capsys.readouterr().out
    assert "plant-mishe-ui.service" in out and "GREEN pid 222" in out


def test_cgroup_path_requires_the_unified_line():
    read = fake_read({"/proc/9/cgroup": "1:name=systemd:/legacy\n"})
    try:
        mod.cgroup_path(9, read)
    except RuntimeError as exc:
        assert "unified" in str(exc)
    else:
        raise AssertionError("a cgroup file without 0:: must not be read as a path")


def test_ratio_is_an_argument(capsys):
    assert main(["--ratio", "0.99"], tmux=fake_tmux({}), read=fake_read(files(peak=500 * MIB, cap=512 * MIB))) == 0


def test_spent_peak_names_anon_and_oom_kills_not_a_kill_prediction():
    """A peak at the cap that is page cache with no OOM kill says so; it does not predict a kill."""
    base = f"/sys/fs/cgroup{CGROUP}"
    readings = files(peak=1024 * MIB, current=226 * MIB, cap=1024 * MIB)
    readings[f"{base}/memory.events"] = "low 0\nhigh 0\nmax 6619\noom 0\noom_kill 0\n"
    readings[f"{base}/memory.stat"] = "anon 37941248\nfile 194936832\n"
    code, line = mod.read_server(4242, 0.9, fake_read(readings))
    assert code == 0
    assert "has since fallen back" in line
    assert "no OOM kill" in line
    assert "anon 36M of current 226M" in line
    assert "now anon is 4% of the cap" in line
    assert "6619 cap-reclaim event(s)" in line
    assert "next step" not in line


def test_current_at_cap_with_low_anon_is_green():
    # 2026-12-25 live shape: current 1024M of 1024M, anon 51M, 119194 cap-reclaim events,
    # no OOM kill. File and kernel memory fill the cap; judging memory.current kept the alarm RED.
    base = f"/sys/fs/cgroup{CGROUP}"
    readings = files(peak=1024 * MIB, current=1024 * MIB, cap=1024 * MIB)
    readings[f"{base}/memory.events"] = "max 119194\noom_kill 0\n"
    readings[f"{base}/memory.stat"] = f"anon {51 * MIB}\nfile {900 * MIB}\n"
    code, line = mod.read_server(4242, 0.9, fake_read(readings))
    assert code == 0 and "GREEN" in line and "file and kernel memory, not all reclaimable" in line
    assert "anon 5% is below 90%" in line


def test_anon_at_ratio_now_is_red_even_when_current_matches():
    base = f"/sys/fs/cgroup{CGROUP}"
    readings = files(peak=1024 * MIB, current=1024 * MIB, cap=1024 * MIB)
    readings[f"{base}/memory.events"] = "max 3\noom_kill 0\n"
    readings[f"{base}/memory.stat"] = f"anon {950 * MIB}\nfile {70 * MIB}\n"
    code, line = mod.read_server(4242, 0.9, fake_read(readings))
    assert code == 2 and "anon at or above 90% of its cap now" in line


def test_red_reports_real_oom_kills():
    base = f"/sys/fs/cgroup{CGROUP}"
    readings = files(peak=1024 * MIB, current=226 * MIB, cap=1024 * MIB)
    readings[f"{base}/memory.events"] = "max 3\noom_kill 2\n"
    code, line = mod.read_server(4242, 0.9, fake_read(readings))
    assert code == 2
    assert "2 OOM kill(s) in this life" in line


def test_uncapped_cgroup_separates_the_server_peak_from_the_scope_peak():
    # 2026-12-18 live shape: the outer server sits in a login session scope, memory.peak 1059M,
    # while the tmux server itself (pid 577276) peaked at 67M. Without VmHWM the line reads as
    # if the plants server had used the whole scope peak.
    readings = files(cap=None, peak=1059 * MIB)
    readings["/proc/4242/status"] = "Name:\ttmux\nVmHWM:\t   67028 kB\nVmRSS:\t   61656 kB\n"
    code, line = mod.read_server(4242, 0.9, fake_read(readings))
    assert code == 3
    assert "peak 1059M in this life" in line
    assert "of which the server itself peaked at 65M (VmHWM)" in line


def test_uncapped_cgroup_without_a_readable_status_keeps_the_plain_peak():
    code, line = mod.read_server(4242, 0.9, fake_read(files(cap=None, peak=1059 * MIB)))
    assert code == 3 and "peak 1059M in this life" in line and "VmHWM" not in line

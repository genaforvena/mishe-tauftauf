"""The host load tripwire reads MemAvailable and IO PSI, not memory PSI alone (Qwen4 trial, 2026-12-10)."""
import importlib.util
from pathlib import Path

CHECK = Path(__file__).resolve().parent.parent / "checks" / "host-load-tripwire.py"
spec = importlib.util.spec_from_file_location("host_load_tripwire", CHECK)
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)


def fake_proc(tmp_path, available_kb, io_avg10, mem_avg10=0.07):
    (tmp_path / "pressure").mkdir(exist_ok=True)
    (tmp_path / "meminfo").write_text(f"MemTotal:  32787668 kB\nMemAvailable:  {available_kb} kB\n")
    (tmp_path / "pressure" / "io").write_text(
        f"some avg10={io_avg10:.2f} avg60=1.00 avg300=1.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    (tmp_path / "pressure" / "memory").write_text(
        f"some avg10={mem_avg10:.2f} avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    return str(tmp_path)


def test_quiet_host_is_green(tmp_path):
    code, line = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 0.5))
    assert code == tw.GREEN
    assert line.startswith("GREEN")


def test_low_available_memory_is_red_even_with_zero_memory_psi(tmp_path):
    # The 06:59Z trip: memory PSI ~0, MemAvailable 8.6 GB. 8.6 GB is above 6 GB, so IO must carry it;
    # 5.5 GB with quiet IO is the memory limit itself.
    code, line = tw.verdict(fake_proc(tmp_path, int(5.5 * 1024 * 1024), 2.0, mem_avg10=0.0))
    assert code == tw.RED
    assert "MemAvailable" in line


def test_io_pressure_above_15_is_red_with_memory_psi_near_zero(tmp_path):
    # Observed trip: IO PSI avg10 23 while memory PSI stayed ~0 and MemAvailable was 8.6 GB.
    code, line = tw.verdict(fake_proc(tmp_path, int(8.6 * 1024 * 1024), 23.0, mem_avg10=0.07))
    assert code == tw.RED
    assert "IO PSI some avg10 23" in line
    assert "MemAvailable" not in line.split("RED", 1)[1].split("(", 1)[0]


def test_io_exactly_at_limit_is_not_red(tmp_path):
    code, _ = tw.verdict(fake_proc(tmp_path, 24 * 1024 * 1024, 15.0))
    assert code == tw.GREEN


def test_missing_io_pressure_is_unknown_not_green(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (tmp_path / "pressure" / "io").unlink()
    code, line = tw.verdict(proc)
    assert code == tw.UNKNOWN
    assert "io pressure" in line


def test_missing_meminfo_line_is_unknown(tmp_path):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 1.0)
    (tmp_path / "meminfo").write_text("MemTotal:  32787668 kB\n")
    code, _ = tw.verdict(proc)
    assert code == tw.UNKNOWN


def test_cli_exit_codes_follow_verdict(tmp_path, capsys):
    proc = fake_proc(tmp_path, 24 * 1024 * 1024, 40.0)
    assert tw.main(["--proc", proc]) == tw.RED
    assert "host-load-tripwire: RED" in capsys.readouterr().out

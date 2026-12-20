"""Tunnel transfer line: a dead or short read is UNKNOWN, never a calm rate, and the cache bounds the reads."""
import importlib.util
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _load_view():
    spec = importlib.util.spec_from_file_location("network_view_transfer_test", REPO / "tools" / "network_view.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


view = _load_view()
# The loaded module resolves the site home from the shell, so a test that let it write the run
# file would write the live window's history. Keep every run under a disposable temp dir.
_RUN_DIR = tempfile.TemporaryDirectory(prefix="transfer-run-")
view.TRANSFER_RUN_FILE = Path(_RUN_DIR.name) / "transfer-run.json"
NOW = 1_800_000_000.0
N = view.TRANSFER_BYTES


def _read(tunnel=None, direct=None, code=200, rc=0):
    lines = []
    if tunnel is not None:
        lines.append(f"TUNNEL {code} {tunnel} {N} {rc}")
    if direct is not None:
        lines.append(f"DIRECT {code} {direct} {N} {rc}")
    return "\n".join(lines) + "\n"


def test_rates_from_one_read():
    tunnel, direct = view.transfer_rates(_read(tunnel=500_000, direct=20_000_000))
    assert tunnel == 0.5 and direct == 20.0


def test_short_read_is_none_not_a_rate():
    text = f"TUNNEL 200 900000 12000 0\nDIRECT 200 20000000 {N} 0\n"
    tunnel, direct = view.transfer_rates(text)
    assert tunnel is None and direct == 20.0


def test_failed_request_line_is_ignored():
    text = f"TUNNEL 200 0 0 0\nDIRECT 200 20000000 {N} 0\n"
    assert view.transfer_rates(text) == (None, 20.0)


def test_error_response_with_a_full_body_is_not_a_rate():
    # curl -w reports a speed and a byte count for an error page too; only a 200 is a rate.
    text = f"TUNNEL 503 1500000 {N} 22\nDIRECT 200 20000000 {N} 0\n"
    assert view.transfer_rates(text) == (None, 20.0)
    assert view.transfer_rates(_read(tunnel=500_000, direct=20_000_000, code=404, rc=22)) == (None, None)


def test_nonzero_curl_exit_is_not_a_rate():
    # A transfer cut off after the body was counted can still print the requested size; the
    # exit code (28 timeout, 22 HTTP error, 56 recv failure) says it did not complete.
    text = f"TUNNEL 200 1500000 {N} 28\nDIRECT 200 20000000 {N} 0\n"
    assert view.transfer_rates(text) == (None, 20.0)


def test_old_four_field_line_is_ignored():
    # Lines without the exitcode field cannot be judged complete, so they are not rates.
    assert view.transfer_rates(f"TUNNEL 200 1500000 {N}\n") == (None, None)

def test_dead_ssh_path_is_unknown_not_a_partial(monkeypatch):
    # ssh to a dead router exits 255 with no lines; a partial stdout is never parsed as a pair.
    class Done:
        returncode = 255
        stdout = f"TUNNEL 200 1500000 {N} 0\n"

    monkeypatch.setattr(view.subprocess, "run", lambda *a, **k: Done())
    assert view._run_transfer(None) == (None, None)


def test_garbage_read_is_unknown():
    assert view.transfer_rates("ash: curl: not found\n") == (None, None)
    assert view.transfer_text(*view.transfer_rates("")).startswith("UNKNOWN")


def test_collapse_is_named():
    line = view.transfer_text(0.5, 20.0)
    assert "COLLAPSE" in line and "40x slower" in line


def test_ordinary_ratio_has_no_collapse():
    line = view.transfer_text(5.0, 10.0)
    assert "COLLAPSE" not in line and "2.0x slower" in line


def test_a_faster_tunnel_is_named_faster_not_slower():
    # Live 2026-12-14 06:41Z: "tunnel 1.97 MB/s vs direct 1.1 MB/s, tunnel 0.5x slower" while the
    # tunnel was the faster path. The ratio was always direct/tunnel and the word always "slower".
    line = view.transfer_text(2.0, 1.0)
    assert "slower" not in line and "COLLAPSE" not in line
    assert line.endswith(", tunnel 2.0x faster"), line


def test_the_same_rate_on_both_paths_is_not_a_slowdown():
    line = view.transfer_text(5.0, 5.0)
    assert "slower" not in line and "faster" not in line and "the same rate" in line, line


def test_one_missing_path_is_named():
    assert view.transfer_text(None, 20.0) == "tunnel UNKNOWN, direct 20.0 MB/s"
    assert view.transfer_text(0.5, None) == "tunnel 0.50 MB/s, direct UNKNOWN"


def _reset():
    view._transfer.update(at=0.0, text=None, read_at=0.0, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = 0.0
    view._transfer_down.update(at=0.0, text=None, read_at=0.0, failed_at=None, tunnel=None, direct=None,
                               clause=None, pairs=[])
    view.TRANSFER_RUN_FILE.unlink(missing_ok=True)


def test_failed_read_is_cached_and_not_retried():
    _reset()
    calls = []

    def boom(cmd):
        calls.append(cmd)
        raise OSError("ssh down")

    first = view.transfer_line(NOW, text_fn=boom)
    second = view.transfer_line(NOW + 60, text_fn=boom)
    assert first.startswith("UNKNOWN") and second.startswith("UNKNOWN")
    assert len(calls) == 1  # the failed read is cached too


def test_failed_retry_keeps_the_number_but_marks_it():
    _reset()
    view.transfer_line(NOW, text_fn=lambda cmd: _read(tunnel=500_000, direct=20_000_000))

    def boom(cmd):
        raise OSError("ssh down")

    line = view.transfer_line(NOW + view.TRANSFER_EVERY_S + 1, text_fn=boom)
    # One pair is not a collapse: the marker needs a run (see transfer_run_text).
    assert "COLLAPSE" not in line and "40x slower" in line and "FAILED RETRY" in line
    assert f"({int(view.TRANSFER_EVERY_S + 1)} s ago)" in line  # the age is the last good read's


def test_reading_goes_stale_after_the_max_age():
    _reset()
    view.transfer_line(NOW, text_fn=lambda cmd: _read(tunnel=500_000, direct=20_000_000))

    def boom(cmd):
        raise OSError("ssh down")

    line = view.transfer_line(NOW + view.TRANSFER_MAX_AGE_S + 1, text_fn=boom)
    assert "STALE" in line and "FAILED RETRY" in line and "40x slower" in line


def test_down_forces_fresh_check_inside_the_quarter_hour():
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=500_000, direct=20_000_000)

    view.transfer_line(NOW, text_fn=read)
    line = view.transfer_line(NOW + 60, text_fn=read, down=True)
    assert len(calls) == 2  # DOWN forced a fresh pair well inside TRANSFER_EVERY_S
    assert "during DOWN checked 0 s ago" in line


def test_down_check_is_bounded_not_per_redraw():
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=None, direct=20_000_000)

    view.transfer_line(NOW, text_fn=read, down=True)
    view.transfer_line(NOW + 60, text_fn=read, down=True)
    assert len(calls) == 1  # the 180 s DOWN cadence still bounds the reads
    line = view.transfer_line(NOW + view.TRANSFER_DOWN_EVERY_S + 1, text_fn=read, down=True)
    assert len(calls) == 2
    assert "tunnel leg is the one not answering" in line


def test_down_clause_names_only_what_was_measured():
    assert "tunnel leg is the one not answering" in view.down_check_clause(None, 20.0)
    assert "direct WAN leg is the one not answering" in view.down_check_clause(0.5, None)
    assert "does not name a leg" in view.down_check_clause(0.5, 20.0)
    assert "cannot tell tunnel from ISP" in view.down_check_clause(None, None)


def test_down_check_with_nothing_measured_says_it_cannot_tell():
    _reset()

    def boom(cmd):
        raise OSError("ssh down")

    line = view.transfer_line(NOW, text_fn=lambda cmd: _read(tunnel=500_000, direct=20_000_000))
    assert "UNKNOWN" not in line.split(";")[0]
    line = view.transfer_line(NOW + 60, text_fn=boom, down=True)
    assert "cannot tell tunnel from ISP" in line
    assert line.startswith("tunnel 0.50 MB/s")  # the cached number is kept, not replaced by a failure


def test_down_clause_disappears_when_not_down():
    _reset()
    view.transfer_line(NOW, text_fn=lambda cmd: _read(tunnel=None, direct=20_000_000), down=True)
    line = view.transfer_line(NOW + 60, text_fn=lambda cmd: _read(tunnel=500_000, direct=20_000_000))
    assert "during DOWN" not in line


def test_a_redraw_moments_later_reuses_the_last_pair():
    # The view redraws every few seconds; the transfer pair is the only reading that leaves the
    # host, so an expired quarter-hour cache must not turn each redraw into a fresh ssh wait.
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=500_000, direct=20_000_000)

    view.transfer_line(NOW, text_fn=read)
    view._transfer["at"] = 0.0  # the quarter-hour cache is due, but the last try is 3 s old
    line = view.transfer_line(NOW + 3, text_fn=read)
    assert len(calls) == 1
    assert "(3 s ago)" in line  # the reading's own age, never a fresh-looking number
    view.transfer_line(NOW + view.TRANSFER_REDRAW_MIN_S + 1, text_fn=read)
    assert len(calls) == 2


def test_one_outlier_pair_does_not_flip_the_collapse_marker():
    # Five pairs with a steady ~5 MB/s tunnel, then one noisy pair at 0.6 MB/s: the median
    # stays near 5, so the same tunnel state does not read COLLAPSE from one bad sample.
    pairs = [(5.0, 5.6), (5.9, 5.8), (0.6, 5.9), (5.7, 5.7)]
    assert "COLLAPSE" not in view.transfer_run_text(pairs)
    pairs.append((5.8, 5.9))
    assert "COLLAPSE" not in view.transfer_run_text(pairs)
    assert "median of 5 pairs" in view.transfer_run_text(pairs)


def test_a_run_of_slow_tunnel_pairs_is_a_collapse():
    # 10 MB pairs: a healthy tunnel runs ~4.5-5.5 MB/s against a ~11-35 MB/s direct path
    # (2.4-8x), so COLLAPSE needs the tunnel more than 10x slower.
    pairs = [(0.8, 22.0), (0.6, 24.0), (0.9, 21.0)]
    assert "COLLAPSE" in view.transfer_run_text(pairs)


def test_the_run_names_the_tunnel_spread_beside_its_median():
    # A median alone cannot say whether every pair agreed: 0.64-1.64 MB/s in one state was the
    # finding that made the marker need a run, so the line keeps the range visible.
    pairs = [(1.0, 5.8), (0.8, 5.9), (1.1, 5.7), (0.64, 5.85), (1.64, 5.75)]
    line = view.transfer_run_text(pairs)
    assert "median of 5 pairs" in line and "tunnel 0.64-1.64" in line, line



def test_two_pairs_are_not_enough_for_the_marker():
    pairs = [(0.5, 5.8), (0.4, 5.9)]
    line = view.transfer_run_text(pairs)
    assert "COLLAPSE" not in line and "x slower" in line


def test_a_missing_leg_is_shown_not_hidden_by_older_pairs():
    pairs = [(5.0, 5.8), (5.1, 5.9), (None, 5.7)]
    line = view.transfer_run_text(pairs)
    assert line == "tunnel UNKNOWN, direct 5.7 MB/s", line


def test_the_run_is_bounded_to_recent_pairs():
    _reset()
    for i in range(view.TRANSFER_SAMPLES + 3):
        view._store_transfer(view._transfer, 500_000, 20_000_000, NOW + i)
    assert len(view._transfer["pairs"]) == view.TRANSFER_SAMPLES


def test_the_run_survives_a_restart_with_its_age():
    # A re-exec onto a new pin must not wipe the run: COLLAPSE needs three pairs and a restarted
    # view used to start at zero, so a steadily slow tunnel almost never showed the marker.
    _reset()
    view.TRANSFER_RUN_FILE.unlink(missing_ok=True)
    for i, (t, d) in enumerate([(0.6, 22.0), (0.7, 24.0), (0.5, 21.0)]):
        view._store_transfer(view._transfer, t, d, NOW + i, persist=True)
    view._transfer.update(at=NOW, text=None, read_at=NOW + 2, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = NOW + 2
    line = view.transfer_line(NOW + 2)
    assert "COLLAPSE" in line and "median of 3 pairs" in line, line
    assert "(0 s ago)" in line  # the loaded run's own read time, not "now"


def test_a_restart_waits_out_the_loaded_pair_cache():
    # A fresh process (re-exec on edit or a restart) loads the saved run. Its last measurement is
    # the cache clock: while that pair is younger than TRANSFER_EVERY_S the view must show it
    # instead of spending another 10 MB pair immediately; once the cache has run out it measures.
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=500_000, direct=20_000_000)

    saved_at = NOW - 60
    view._transfer_run_store([(4.9, 32.0), (5.0, 33.0)], saved_at)
    view._transfer.update(at=0.0, text=None, read_at=0.0, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = 0.0
    line = view.transfer_line(NOW, text_fn=read)
    assert calls == [] and "(60 s ago)" in line, line
    assert "median of 2 pairs" in line and "4.95 MB/s" in line, line

    # The same loaded run past its half hour is due: one fresh pair is taken and joins the run.
    _reset()
    view._transfer_run_store([(4.9, 32.0), (5.0, 33.0)], NOW - view.TRANSFER_EVERY_S - 1)
    line = view.transfer_line(NOW, text_fn=read)
    assert len(calls) == 1 and "(0 s ago)" in line and "median of 3 pairs" in line, line


def test_a_saved_run_a_few_seconds_ahead_is_clock_skew():
    # Small clock skew between writer and reader must not spend a fresh pair or show a negative age.
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=500_000, direct=20_000_000)

    view._transfer_run_store([(4.9, 32.0), (5.0, 33.0)], NOW + 5)
    view._transfer.update(at=0.0, text=None, read_at=0.0, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = 0.0
    line = view.transfer_line(NOW, text_fn=read)
    assert calls == [] and "(0 s ago)" in line, line


def test_a_saved_run_far_in_the_future_is_untrusted():
    # A run stamped beyond the skew tolerance (host clock stepped back, or a damaged/foreign file)
    # used to set `at` in the future: no fresh pair until that time, a negative age, and STALE
    # never fired. Drop the run and measure one bounded pair now; a failed read is UNKNOWN.
    _reset()
    calls = []

    def read(cmd):
        calls.append(cmd)
        return _read(tunnel=500_000, direct=20_000_000)

    view._transfer_run_store([(4.9, 32.0), (5.0, 33.0)], NOW + view.TRANSFER_FUTURE_SKEW_S + 1)
    view._transfer.update(at=0.0, text=None, read_at=0.0, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = 0.0
    line = view.transfer_line(NOW, text_fn=read)
    assert len(calls) == 1 and "(0 s ago)" in line and "median of" not in line, line
    assert view._transfer_run_load(NOW)[0] == [(0.5, 20.0)]

    _reset()
    view._transfer_run_store([(4.9, 32.0), (5.0, 33.0)], NOW + view.TRANSFER_FUTURE_SKEW_S + 1)
    view._transfer.update(at=0.0, text=None, read_at=0.0, failed_at=None, pairs=[])
    view._transfer_attempted_at[0] = 0.0
    line = view.transfer_line(NOW, text_fn=lambda cmd: _read(code=500, rc=22))
    assert line.startswith("UNKNOWN (no transfer measured)"), line


def test_a_malformed_run_file_is_no_run():
    _reset()
    view.TRANSFER_RUN_FILE.write_text('{"read_at": 1, "bytes": %d, "pairs": [[0.5, 20.0], [true, 3], ["x", 4], [1]]}' % N)
    pairs, read_at = view._transfer_run_load()
    assert pairs == [(0.5, 20.0)] and read_at == 1.0


def test_a_run_from_another_transfer_size_is_dropped():
    # The switch from 1 MB completion rates to 10 MB bulk rates must not fold old pairs into
    # the new median; a pre-size file has no bytes field and is treated the same way.
    _reset()
    view.TRANSFER_RUN_FILE.write_text('{"read_at": 1, "pairs": [[1.46, 5.55], [0.82, 5.60]]}')
    assert view._transfer_run_load() == ([], 0.0)
    view.TRANSFER_RUN_FILE.write_text('{"read_at": 1, "bytes": 1000000, "pairs": [[0.82, 5.60]]}')
    assert view._transfer_run_load() == ([], 0.0)


def test_the_down_copy_does_not_persist_a_duplicate():
    _reset()
    view.TRANSFER_RUN_FILE.unlink(missing_ok=True)
    view.transfer_line(NOW, text_fn=lambda cmd: _read(tunnel=500_000, direct=20_000_000), down=True)
    stored = view._transfer_run_load(NOW)[0]
    assert stored == [(0.5, 20.0)], stored

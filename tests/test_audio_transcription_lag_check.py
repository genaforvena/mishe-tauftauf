"""checks/audio-transcription-lag.py: a FIFO transcription lag past the recent-window anchor.

The lag of 60 s is the threshold that motivated bc450b56d (the recent-rate cut follows
captured rows). These tests drive the reading on synthetic journals: the 2026-12-21
stall class is RED, a normal hour is GREEN, a camera-only hour is GREEN with the reason
naming no FIFO rows, and missing or empty evidence is UNKNOWN.
"""
import importlib.util
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "audio_transcription_lag", REPO / "checks/audio-transcription-lag.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

FIFO = "/home/mesh-home/.config/goluboytooth/capture.fifo"
CAMERA = "plughw:CARD=Camera,DEV=0"
NOW = 1_800_000_000.0


def write_journal(home: Path, rows: list[dict]) -> Path:
    path = home / check.JOURNAL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def row(t: float, source: str = FIFO, *, elapsed_s=1.0, mode="listen",
        queue_wait_s=None, worker_cold=None, own_cpu_stall_s=None) -> dict:
    r = {"mode": mode, "source": source, "t": t, "elapsed_s": elapsed_s,
         "status": "NO_SPEECH"}
    if queue_wait_s is not None:
        r["queue_wait_s"] = queue_wait_s
    if worker_cold is not None:
        r["worker_cold"] = worker_cold
    if own_cpu_stall_s is not None:
        r["own_cpu_stall_s"] = own_cpu_stall_s
    return r


def test_lag_threshold_matches_the_listener_anchor():
    tools = str(REPO / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import audio_listener
    assert check.LAG_S == audio_listener.KEEP_RECENT_S


def test_slow_row_line_splits_queue_from_classify(tmp_path):
    # Live 2026-12-23 20:59Z: all 10 rows over 3 s had queue_wait <= 0.49 s while
    # classify reached 5.75 s. The RED line must say which half is slow.
    write_journal(tmp_path, [row(NOW - 200, elapsed_s=70.0, queue_wait_s=0.4),
                             row(NOW - 100, elapsed_s=65.0, queue_wait_s=2.0),
                             row(NOW - 50, elapsed_s=1.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.RED
    assert "over the 2 carrying queue_wait_s: queue 2 s, classify 69.6 s" in r["why"]

def test_untagged_slow_rows_keep_the_plain_elapsed_line(tmp_path):
    write_journal(tmp_path, [row(NOW - 200, elapsed_s=77.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.RED
    assert "queue_wait_s" not in r["why"] and "77 s" in r["why"]


def test_green_line_names_the_slow_tail_cold_vs_cpu_stall(tmp_path):
    # Live 2026-12-23 21:42-22:26Z: every non-cold slow row carried slice CPU stall
    # (2.25-6.07 s) while the one row under 0.5 s stall was a cold worker. The GREEN
    # hour line must keep the two causes apart without turning into RED.
    write_journal(tmp_path, [
        row(NOW - 300, elapsed_s=7.13, worker_cold=True, own_cpu_stall_s=0.2),
        row(NOW - 250, elapsed_s=4.84, worker_cold=False, own_cpu_stall_s=3.89),
        row(NOW - 200, elapsed_s=5.10, worker_cold=False, own_cpu_stall_s=4.05),
        row(NOW - 150, elapsed_s=0.64, worker_cold=False, own_cpu_stall_s=0.07),
    ])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert "3 over 3 s, 1 cold worker, max slice CPU stall 4.05 s" in r["why"]


def test_slow_tail_is_omitted_when_no_row_is_slow(tmp_path):
    write_journal(tmp_path, [row(NOW - 100, elapsed_s=0.7),
                             row(NOW - 50, elapsed_s=1.2, worker_cold=True)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert " over 3 s" not in r["why"] and "stall" not in r["why"]


def test_slow_tail_without_stall_field_still_counts_rows(tmp_path):
    # Older rows have no own_cpu_stall_s; the count is still named, without a stall clause.
    write_journal(tmp_path, [row(NOW - 100, elapsed_s=4.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert "1 over 3 s" in r["why"] and "stall" not in r["why"]

def test_fifo_row_over_sixty_seconds_is_red(tmp_path):
    write_journal(tmp_path, [row(NOW - 300, elapsed_s=7.0),
                             row(NOW - 200, elapsed_s=77.38),
                             row(NOW - 100, elapsed_s=8.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.RED
    assert "1 FIFO row(s) took over 60 s" in r["why"]
    assert "77.38 s" in r["why"]


def test_normal_fifo_hour_is_green(tmp_path):
    write_journal(tmp_path, [row(NOW - 300), row(NOW - 293, elapsed_s=60.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert "2 FIFO transcription(s)" in r["why"]


def test_camera_only_hour_is_green_and_names_no_fifo(tmp_path):
    write_journal(tmp_path, [row(NOW - 60, source=CAMERA, elapsed_s=120.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert "no FIFO transcriptions" in r["why"]
    # The tail holds no FIFO row at all: the line must say that, not imply a healthy FIFO.
    assert "no FIFO row in the journal tail" in r["why"]


def test_no_fifo_in_window_names_the_age_of_the_newest_fifo_row(tmp_path):
    # 2026-12-23: the bridge fed no FIFO from 06:35Z and the detail read only "no FIFO
    # transcriptions", which a reader takes as a healthy FIFO judge. The age separates them.
    write_journal(tmp_path, [row(NOW - 4 * 3600 - 300, elapsed_s=1.0),
                             row(NOW - 60, source=CAMERA, elapsed_s=120.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN
    assert "last FIFO row 4h05m ago" in r["why"]


def test_age_words_rounds_down_to_the_minute():
    assert check._age_words(59) == "0m"
    assert check._age_words(60) == "1m"
    assert check._age_words(3 * 3600 + 54 * 60 + 59) == "3h54m"
    assert check._age_words(-5) == "0m"


def test_old_lag_outside_the_window_is_green(tmp_path):
    write_journal(tmp_path, [row(NOW - 7200, elapsed_s=111.0), row(NOW - 60, elapsed_s=5.0)])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.GREEN


def test_missing_or_empty_journal_is_unknown(tmp_path):
    assert check.measure(tmp_path, now=NOW)["verdict"] == check.UNKNOWN
    write_journal(tmp_path, [row(NOW - 60, source=CAMERA)])
    assert check.measure(tmp_path, now=NOW, window_s=30)["verdict"] == check.UNKNOWN
    # Only non-listen rows in the window also count as no evidence.
    write_journal(tmp_path, [row(NOW - 10, mode="hint")])
    assert check.measure(tmp_path, now=NOW)["verdict"] == check.UNKNOWN


def test_fifo_row_without_elapsed_is_red_not_absent(tmp_path):
    # A worker exception (TimeoutExpired) writes no elapsed_s: it is a stall, not silence.
    write_journal(tmp_path, [{"mode": "listen", "source": FIFO, "t": NOW - 200,
                              "reason": "TimeoutExpired: GIGAAM_TIMEOUT_S"}])
    r = check.measure(tmp_path, now=NOW)
    assert r["verdict"] == check.RED
    assert "failed without a lag reading" in r["why"]

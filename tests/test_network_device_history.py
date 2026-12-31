"""A device that answers now still shows its silent runs from the last 24 h."""
import importlib.util
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
spec = importlib.util.spec_from_file_location("nb_history_under_test", REPO / "tools" / "network_boundary.py")
nb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nb)

NOW = 1_795_600_000.0
NAME = "iMac-Rozalia"


def row(ts, ok):
    dev = {"ok": True, "avg_ms": 50.0, "loss_pct": 0.0} if ok else {"ok": False, "why": "no reply"}
    return {"ts": ts, "devices": {NAME: dev}}


def off_wifi_row(ts):
    """A failed sample where the router's listing says the device is absent from Wi-Fi."""
    dev = {"ok": False, "why": "no reply", "neigh": "INCOMPLETE", "wifi": "ABSENT"}
    return {"ts": ts, "devices": {NAME: dev}}


class DeviceHistory(unittest.TestCase):
    def test_no_failures_is_empty(self):
        rows = [row(NOW - 600, True), row(NOW - 300, True)]
        self.assertEqual(nb.device_outage_phrase(rows, NAME, NOW), "")

    def test_two_runs_counted_and_newest_answer_does_not_hide_them(self):
        rows = [
            row(NOW - 20000, False), row(NOW - 19800, False), row(NOW - 19600, False), row(NOW - 19400, True),
            row(NOW - 9000, False), row(NOW - 8800, False), row(NOW - 8600, True),
            row(NOW - 60, True),
        ]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("silent in 2 runs over the last 24 h", phrase)
        self.assertIn("longest 0.1 h", phrase)

    def test_failures_older_than_24h_are_ignored(self):
        rows = [row(NOW - 90000, False), row(NOW - 89000, False), row(NOW - 60, True)]
        self.assertEqual(nb.device_outage_phrase(rows, NAME, NOW), "")

    def test_unmeasured_gap_does_not_extend_a_run(self):
        # two failed samples 5 h apart with no rows between: the gap is UNKNOWN, not 5 h of silence
        rows = [row(NOW - 18000, False), row(NOW - 13000, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("silent in 2 runs over the last 24 h", phrase)
        self.assertIn("longest 0.0 h", phrase)

    def test_failed_samples_within_gap_limit_still_form_one_run(self):
        rows = [row(NOW - 3000, False), row(NOW - 2800, False), row(NOW - 2600, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("silent in 1 run over", phrase)
        self.assertIn("longest 0.1 h", phrase)

    def test_a_run_with_no_containment_trip_is_named_unexplained(self):
        rows = [row(NOW - 18000, False), row(NOW - 17800, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=lambda a, b: None)
        self.assertIn("1 with no containment trip logged, UNKNOWN not calm", phrase)

    def test_a_run_inside_a_containment_pause_is_explained(self):
        rows = [row(NOW - 18000, False), row(NOW - 17800, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=lambda a, b: (a, b))
        self.assertIn("each inside a containment pause", phrase)
        self.assertNotIn("UNKNOWN not calm", phrase)

    def test_a_run_the_router_reports_off_wifi_is_not_called_unexplained(self):
        # Live 2026-12-19: iPad-Rozalia was absent from the router listing for 1.8 h while
        # every ping failed; the head says off the Wi-Fi, so the history must not call the
        # same run an unexplained silence with no containment trip.
        rows = [off_wifi_row(NOW - 3600), off_wifi_row(NOW - 3000), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("1 off the Wi-Fi", phrase)
        self.assertNotIn("with no containment trip logged", phrase)
        self.assertNotIn("UNKNOWN not calm", phrase)

    def test_a_run_that_leaves_wifi_is_off_wifi_from_its_newest_sample(self):
        # Live 2026-12-19: iPad-Rozalia failed two samples while still associated, then the
        # router no longer listed it; the newest failed sample decides, so the run reads as
        # the device away rather than an unexplained silence.
        rows = [
            {"ts": NOW - 3600, "devices": {NAME: {"ok": False, "why": "no reply",
                                                  "wifi": "ASSOCIATED"}}},
            off_wifi_row(NOW - 3000), row(NOW - 60, True),
        ]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("1 off the Wi-Fi", phrase)
        self.assertNotIn("UNKNOWN not calm", phrase)

    def test_a_run_whose_newest_sample_is_associated_stays_unexplained(self):
        # The device is listed back on Wi-Fi and still silent: the off-Wi-Fi state is not
        # the newest evidence, so the run keeps the unexplained wording.
        rows = [
            off_wifi_row(NOW - 3600),
            {"ts": NOW - 3000, "devices": {NAME: {"ok": False, "why": "no reply",
                                                  "wifi": "ASSOCIATED"}}},
            row(NOW - 60, True),
        ]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("1 with no containment trip logged, UNKNOWN not calm", phrase)
        self.assertNotIn("off the Wi-Fi", phrase)

    def test_off_wifi_run_and_unexplained_run_are_counted_separately(self):
        rows = [
            off_wifi_row(NOW - 9000), off_wifi_row(NOW - 8800), row(NOW - 8600, True),
            row(NOW - 3000, False), row(NOW - 2800, False), row(NOW - 60, True),
        ]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("1 off the Wi-Fi", phrase)
        self.assertIn("1 with no containment trip logged, UNKNOWN not calm", phrase)

    def test_pause_lookups_run_concurrently_and_a_failed_lookup_is_unchecked_not_unexplained(self):
        # A cold draw used to ask the journal once per silent run, serially (~0.5 s each live).
        # The runs are known upfront, so the lookups overlap. A lookup that raises is unchecked,
        # never "no trip logged": a dead journal fails every lookup at once, and counting each
        # failure as a verified absence would read fast while being wrong.
        import threading
        import time as _time
        rows = [
            row(NOW - 20000, False), row(NOW - 19800, False), row(NOW - 19400, True),
            row(NOW - 9000, False), row(NOW - 8800, False), row(NOW - 8600, True),
            row(NOW - 1000, False), row(NOW - 800, False), row(NOW - 60, True),
        ]
        lock = threading.Lock()
        inflight = {"now": 0, "max": 0}

        def paused(a, b):
            with lock:
                inflight["now"] += 1
                inflight["max"] = max(inflight["max"], inflight["now"])
            _time.sleep(0.3)
            with lock:
                inflight["now"] -= 1
            return None

        start = _time.time()
        phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=paused)
        elapsed = _time.time() - start
        self.assertIn("3 with no containment trip logged, UNKNOWN not calm", phrase)
        self.assertGreaterEqual(inflight["max"], 2, inflight)
        self.assertLess(elapsed, 0.85, elapsed)  # serial would be ~0.9 s of sleeps alone

        def boom(a, b):
            raise RuntimeError("journal gone")

        phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=boom)
        self.assertIn("3 not checked (pause lookup failed), UNKNOWN not calm", phrase)
        self.assertNotIn("with no containment trip logged", phrase)

    def test_a_failed_single_run_lookup_is_unchecked_not_unexplained(self):
        rows = [row(NOW - 18000, False), row(NOW - 17800, False), row(NOW - 60, True)]

        def boom(a, b):
            raise RuntimeError("journal gone")

        phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=boom)
        self.assertIn("1 not checked (pause lookup failed), UNKNOWN not calm", phrase)
        self.assertNotIn("with no containment trip logged", phrase)

    def test_serial_and_parallel_pause_lookups_agree(self):
        # The equivalence claim is checked by the suite, not by reasoning: forcing the
        # pool to one worker must give the same phrase as the default pool, for both a
        # verified-absence mix and a failed-lookup mix. A future change that alters
        # failure aggregation in one path fails against the other.
        rows = [
            row(NOW - 20000, False), row(NOW - 19800, False), row(NOW - 19400, True),
            row(NOW - 9000, False), row(NOW - 8800, False), row(NOW - 8600, True),
            row(NOW - 1000, False), row(NOW - 800, False), row(NOW - 60, True),
        ]

        def mixed(a, b):
            if a < NOW - 15000:
                raise RuntimeError("journal gone")
            return None

        phrase_parallel = nb.device_outage_phrase(rows, NAME, NOW, paused=mixed)
        saved = nb.PAUSE_POOL_MAX
        try:
            nb.PAUSE_POOL_MAX = 1
            phrase_serial = nb.device_outage_phrase(rows, NAME, NOW, paused=mixed)
        finally:
            nb.PAUSE_POOL_MAX = saved
        self.assertEqual(phrase_parallel, phrase_serial)
        self.assertIn("2 with no containment trip logged", phrase_serial)
        self.assertIn("1 not checked (pause lookup failed)", phrase_serial)

    def test_the_pool_bound_is_the_journal_not_the_run_count(self):
        # A reader's point on 5251057: a comment saying the journal subprocess bounds
        # concurrency cannot fail a build. Submit more runs than PAUSE_POOL_MAX and count
        # how many lookups are ever in flight at once: the pool, not len(runs), must cap it.
        # If someone later moves the bound into the wrong layer, this breaks.
        import threading
        import time as _time
        runs = 12
        rows = []
        for i in range(runs):
            base = NOW - 20000 + i * 1200
            rows += [row(base, False), row(base + 100, False), row(base + 200, True)]
        lock = threading.Lock()
        inflight = {"now": 0, "max": 0}

        def paused(a, b):
            with lock:
                inflight["now"] += 1
                inflight["max"] = max(inflight["max"], inflight["now"])
            _time.sleep(0.05)
            with lock:
                inflight["now"] -= 1
            return None

        saved = nb.PAUSE_POOL_MAX
        try:
            nb.PAUSE_POOL_MAX = 3
            phrase = nb.device_outage_phrase(rows, NAME, NOW, paused=paused)
        finally:
            nb.PAUSE_POOL_MAX = saved
        self.assertIn(f"{runs} with no containment trip logged", phrase)
        self.assertLessEqual(inflight["max"], 3, inflight)
        self.assertGreaterEqual(inflight["max"], 2, inflight)

    def test_unreadable_or_future_rows_are_skipped(self):
        rows = [{"ts": "x", "devices": {NAME: {"ok": False}}}, row(NOW + 500, False), row(NOW - 60, True)]
        self.assertEqual(nb.device_outage_phrase(rows, NAME, NOW), "")

    def test_an_open_run_says_it_is_still_running(self):
        # the newest sample failed and no sample followed: the silence is ongoing, not ended
        rows = [row(NOW - 1200, False), row(NOW - 1000, False), row(NOW - 600, False)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("silent in 1 run", phrase)
        self.assertIn("still running since", phrase)
        self.assertNotIn("last ended", phrase)

    def test_a_closed_run_keeps_its_end_time(self):
        rows = [row(NOW - 3600, False), row(NOW - 3400, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("last ended", phrase)
        self.assertNotIn("still running", phrase)

    def test_a_recent_failure_closed_by_a_later_answer_is_not_still_running(self):
        # release 772aa2e review counterexample: failed 100 s ago, answering again 60 s ago
        rows = [row(NOW - 100, False), row(NOW - 60, True)]
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("last ended", phrase)
        self.assertNotIn("still running", phrase)

    def test_open_silence_start_is_the_first_failed_sample_of_the_open_run(self):
        rows = [row(NOW - 3600, True), row(NOW - 1200, False), row(NOW - 600, False)]
        self.assertEqual(nb.device_open_silence_start(rows, NAME, NOW), NOW - 1200)

    def test_open_silence_start_is_none_once_the_device_answers_again(self):
        rows = [row(NOW - 1200, False), row(NOW - 600, False), row(NOW - 60, True)]
        self.assertIsNone(nb.device_open_silence_start(rows, NAME, NOW))

    def test_open_silence_start_is_none_when_the_last_failure_is_stale(self):
        # the last failed sample is too old to call the silence still open
        rows = [row(NOW - 3600, False), row(NOW - 3000, False)]
        self.assertIsNone(nb.device_open_silence_start(rows, NAME, NOW))

    def test_open_silence_start_ends_a_run_at_an_unmeasured_gap(self):
        # a >DEVICE_GAP_S gap ends the old run unmeasured; only failures after it count
        rows = [row(NOW - 5000, False), row(NOW - 3600, False), row(NOW - 300, False)]
        self.assertEqual(nb.device_open_silence_start(rows, NAME, NOW), NOW - 300)

    def test_device_last_on_wifi_returns_last_non_absent_sample(self):
        rows = [
            {"ts": NOW - 7200, "devices": {NAME: {"loss_pct": 0.0, "avg_ms": 1.0, "wifi": "ASSOCIATED"}}},
            {"ts": NOW - 3600, "devices": {NAME: {"loss_pct": 100.0, "avg_ms": None, "wifi": "ABSENT", "why": "no reply"}}},
            {"ts": NOW - 300, "devices": {NAME: {"loss_pct": 100.0, "avg_ms": None, "wifi": "ABSENT", "why": "no reply"}}},
        ]
        self.assertEqual(nb.device_last_on_wifi(rows, NAME, NOW), NOW - 7200)

    def test_device_last_on_wifi_none_when_never_seen_on_wifi(self):
        rows = [
            {"ts": NOW - 300, "devices": {NAME: {"loss_pct": 100.0, "avg_ms": None, "wifi": "ABSENT", "why": "no reply"}}},
        ]
        self.assertIsNone(nb.device_last_on_wifi(rows, NAME, NOW))

    def test_an_open_run_older_than_the_window_keeps_its_real_start(self):
        # Live 2026-12-25: Redmi-10 had not answered for 35 h, but the history tail named
        # the moving 24 h window edge as its start while the head showed the true one.
        start = NOW - 36 * 3600
        rows = [row(start - 600, True)]
        ts = start
        while ts <= NOW - 60:
            rows.append({"ts": ts, "devices": {NAME: {"ok": False, "why": "no reply",
                                                     "wifi": "ABSENT"}}})
            ts += 300
        phrase = nb.device_outage_phrase(rows, NAME, NOW)
        self.assertIn("silent in 1 run over the last 24 h", phrase)
        self.assertIn(f"still running since {nb.since_clock(start, NOW)}", phrase)

    def test_a_device_awake_by_day_and_off_at_night_is_named_as_sleeping(self):
        # Live iMac-Rozalia 2026-12-16: 298/298 answers 04Z-21Z, 1/55 across 23Z-01Z.
        # Its four "silent runs" are one nightly sleep; the phrase must say so while
        # staying UNKNOWN.
        day = 1_765_411_200  # midnight UTC
        now = day + 23 * 3600
        rows = [row(day + h * 3600 + m * 300, 4 <= h <= 21)
                for h in range(24) for m in range(12)]
        phrase = nb.device_outage_phrase(rows, NAME, now)
        self.assertIn("looks asleep (answers 04 to 21Z)", phrase)
        self.assertIn("UNKNOWN not calm", phrase)

    def test_the_wake_hour_border_does_not_hide_the_pattern(self):
        # The iMac's 03Z hour answered 56% (waking up). Judged as a rest hour it would
        # disqualify the pattern, so the hours bordering the awake band are not judged.
        day = 1_765_411_200
        now = day + 23 * 3600
        rows = []
        for h in range(24):
            answers = 12 if 4 <= h <= 21 else (7 if h == 3 else 0)  # 03Z: 58%, waking up
            rows += [row(day + h * 3600 + m * 300, m < answers) for m in range(12)]
        self.assertIn("looks asleep (answers 04 to 21Z)", nb.device_sleep_pattern(rows, NAME, now))

    def test_a_lossy_night_is_not_called_asleep(self):
        # The 2.4 GHz band drops echoes: a device fully answering by day but only half the
        # time at night is lossy, not asleep, and must not be explained as sleeping.
        day = 1_765_411_200
        now = day + 23 * 3600
        rows = [row(day + h * 3600 + m * 300, m < (12 if 4 <= h <= 21 else 6))
                for h in range(24) for m in range(12)]
        self.assertEqual(nb.device_sleep_pattern(rows, NAME, now), "")

    def test_a_short_log_has_no_sleep_verdict(self):
        rows = [row(NOW - 3600, False), row(NOW - 3400, False), row(NOW - 60, True)]
        self.assertEqual(nb.device_sleep_pattern(rows, NAME, NOW), "")

    def test_one_off_hour_is_not_a_sleep_pattern(self):
        # Live android-c8555260fe2d8f99 2026-12-16: answers all day except a single 04Z
        # hour (0/18), with 05Z thin. One bad hour is not a sleep rhythm; the Android
        # is awake almost all day, so "answers 06 to 02Z" misread as a fault or a nap.
        day = 1_765_411_200
        now = day + 23 * 3600
        rows = []
        for h in range(24):
            answers = 0 if h == 4 else 12
            n = 8 if h == 5 else 12
            rows += [row(day + h * 3600 + m * 300, m < answers) for m in range(n)]
        self.assertEqual(nb.device_sleep_pattern(rows, NAME, now), "")

    def test_a_device_awake_all_day_has_no_sleep_pattern_and_does_not_hang(self):
        # All 24 hours awake: the contiguous-band walk must stop at 24, not spin
        # forever on (h+length)%24 in awake. This hung the d155da07 delivery
        # check at 1500 s (faulthandler named this function, 2026-12-16).
        day = 1_765_411_200
        now = day + 23 * 3600
        rows = [row(day + h * 3600 + m * 300, True)
                for h in range(24) for m in range(12)]
        self.assertEqual(nb.device_sleep_pattern(rows, NAME, now), "")

    def test_a_missed_morning_does_not_slide_the_usual_wake_hour(self):
        # Live iMac-Rozalia 2026-12-16: answered 04-21Z yesterday, silent all morning today
        # except one ping at 08:20Z. A rolling 24 h window rewrote "answers 04 to 21Z" to
        # "answers 07 to 21Z" at 06Z and "answers 09 to 21Z" at 08:35Z, so the silence always
        # looked like normal sleep. The phrase must keep the usual hours from the prior day.
        day = 1_765_411_200
        today = day + 86400
        rows = []
        for h in range(24):
            rows += [row(day + h * 3600 + m * 300, 4 <= h <= 21) for m in range(12)]
        for h in range(8):
            rows += [row(today + h * 3600 + m * 300, False) for m in range(12)]
        rows.append(row(today + 8 * 3600 + 1200, False))
        now = today + 8 * 3600 + 1800
        phrase = nb.device_sleep_pattern(rows, NAME, now)
        self.assertIn("looks asleep (answers 04 to 21Z)", phrase)
        self.assertIn("silent at 08Z past its usual wake hour", phrase)
        earlier = nb.device_sleep_pattern(rows, NAME, today + 6 * 3600 + 1800)
        self.assertIn("looks asleep (answers 04 to 21Z)", earlier)
        self.assertNotIn("answers 07", earlier)

    def test_an_answer_inside_usual_hours_has_no_past_wake_suffix(self):
        day = 1_765_411_200
        today = day + 86400
        rows = []
        for h in range(24):
            rows += [row(day + h * 3600 + m * 300, 4 <= h <= 21) for m in range(12)]
        rows.append(row(today + 8 * 3600 + 1500, True))
        phrase = nb.device_sleep_pattern(rows, NAME, today + 8 * 3600 + 1800)
        self.assertIn("looks asleep (answers 04 to 21Z)", phrase)
        self.assertNotIn("past its usual wake hour", phrase)


if __name__ == "__main__":
    unittest.main()

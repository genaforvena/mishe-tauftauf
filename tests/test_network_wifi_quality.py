"""Wi-Fi transmission counters: decoded from read-only iwpriv lines, rate between two reads, UNKNOWN guards."""
import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


boundary = load(REPO / "tools" / "network_boundary.py", "network_boundary_wifi_quality_under_test")
view = load(REPO / "tools" / "network_view.py", "network_view_wifi_quality_under_test")

STAT_LINES = [
    "ra0       stat:",
    "CurrentTemperature              = 61",
    "Tx success                      = 64996413",
    "Tx fail count                   = 11111324, PER=3.3%",
    "Rx success                      = 94293192",
    "Rx with CRC                     = 17635455, PER=0.4%",
    "Last TX Rate					= MCS14, BW20, 0.4us GI, HT_MM, LDPC",
]
NOW = 1_800_000_000.0


def test_decode_counts_and_temperature():
    assert boundary.decode_radio_stats(STAT_LINES) == {
        "tx_ok": 64996413, "tx_fail": 11111324, "rx_ok": 94293192, "rx_crc": 17635455,
        "temp_c": 61, "tx_per": 3.3}


def test_decode_keeps_the_drivers_own_per_apart_from_the_counters():
    stats = boundary.decode_radio_stats(["Tx fail count = 11221647, PER=0.1%"])
    assert stats == {"tx_fail": 11221647, "tx_per": 0.1}
    # an older read without the PER field decodes the counter and no invented rate
    assert boundary.decode_radio_stats(["Tx fail count = 5"]) == {"tx_fail": 5}


def test_decode_without_counters_is_none_not_zero():
    assert boundary.decode_radio_stats(["ra0       stat:", "Last TX Rate = MCS14"]) is None


def radio(band, stats):
    return {"band": band, "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55, "stats": stats}


def router_row(ts, uptime, stats_24, stats_5=None):
    return {"ts": ts, "ok": True, "uptime_s": uptime,
            "radios": [radio("2.4", stats_24), radio("5", stats_5 or {"tx_ok": 1000, "tx_fail": 0})]}


def test_line_shows_since_boot_and_the_last_hour(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000}),
            router_row(NOW - 60, 7940, {"tx_ok": 160000, "tx_fail": 3600, "temp_c": 61})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert "2.4 GHz 1.0% last 49 min" in line, line
    assert "2.2% failed since boot" in line, line
    assert "radio 61 C" in line and "read 60 s ago" in line, line

def test_line_shows_received_garbled_share_last_hour(tmp_path, monkeypatch):
    # rx_crc steps beside the tx counters: 1000 garbled of 10000 received frames in the hour
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000, "rx_ok": 90000, "rx_crc": 9000}),
            router_row(NOW - 60, 7940, {"tx_ok": 160000, "tx_fail": 3600, "rx_ok": 99000, "rx_crc": 10000, "temp_c": 61})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    # 1000 garbled over the 2940 s span is the rejected rate beside the ratio: the share alone
    # moves with how much good traffic the band carried (network/wifi-crc-volume-2026-12-19.md)
    assert "2.4 GHz" in line and "received frames with errors 10.0% last hour (0.3/s rejected)" in line, line
    # the 5 GHz fixture band carries no rx counters: named UNKNOWN, never a quiet radio
    assert "5 GHz" in line and "received frames with errors UNKNOWN" in line, line


def test_received_garbled_is_unknown_after_a_reboot(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000, "rx_ok": 90000, "rx_crc": 9000}),
            router_row(NOW - 60, 100, {"tx_ok": 1000, "tx_fail": 10, "rx_ok": 900, "rx_crc": 90, "temp_c": 61})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert "received frames with errors UNKNOWN" in line, line


def test_each_band_is_its_own_line_and_carries_the_drivers_frame_loss(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000, "tx_per": 3.3}),
            router_row(NOW - 60, 7940, {"tx_ok": 160000, "tx_fail": 3600, "temp_c": 61,
                                        "tx_per": 3.3},
                       {"tx_ok": 5000, "tx_fail": 300, "tx_per": 0.1})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    lines = view.wifi_quality_line(now=NOW).split("\n")
    assert len(lines) == 3, lines
    assert lines[0].startswith("2.4 GHz ") and "sent-frame failure rate (radio driver) 3.3%" in lines[0], lines
    assert lines[1].startswith("5 GHz ") and "sent-frame failure rate (radio driver) 0.1%" in lines[1], lines
    # the caveat and the age sit on their own trailing line so no band line overflows the pane
    assert lines[2] == ("radio 61 C; sent-frame failure rate (radio driver) "
                        "averaging window unknown; read 60 s ago"), lines
    # a read without the driver's PER keeps the attempts figure, invents no rate, and says UNKNOWN
    # rather than dropping the clause: an absent number must not read as a quiet radio
    rows[-1]["radios"][0]["stats"].pop("tx_per")
    rows[-1]["radios"][1]["stats"].pop("tx_per")
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = view.wifi_quality_line(now=NOW)
    assert "since boot" in line, line
    assert line.count("sent-frame failure rate (radio driver) UNKNOWN") == 2, line


def test_the_caveat_names_the_lifetime_share_only_when_the_per_matches_it(tmp_path, monkeypatch):
    # The PER is the driver's own number; the tail may only say what it divides when every read
    # agrees with the since-boot share to the printed resolution. Two matching reads: named.
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000, "tx_per": 2.9},
                       {"tx_ok": 5000, "tx_fail": 200, "tx_per": 3.8}),
            router_row(NOW - 60, 7940, {"tx_ok": 103000, "tx_fail": 3100, "tx_per": 2.9},
                       {"tx_ok": 5200, "tx_fail": 208, "tx_per": 3.8})]
    write_rows(tmp_path, monkeypatch, rows)
    tail = view.wifi_quality_line(now=NOW).split("\n")[2]
    assert "rests on lifetime attempts" in tail and "2 reads" in tail, tail
    assert "averaging window unknown" in tail, tail
    # One read a point off (4.0 printed against a 3.0 share): the PER is some shorter window,
    # so the tail keeps the plain unknown rather than claiming a lifetime it does not match.
    rows[-1]["radios"][0]["stats"]["tx_per"] = 4.0
    write_rows(tmp_path, monkeypatch, rows)
    tail = view.wifi_quality_line(now=NOW).split("\n")[2]
    assert tail.endswith("sent-frame failure rate (radio driver) averaging window unknown; "
                         "read 60 s ago"), tail


def test_line_is_unknown_when_the_counters_are_missing(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [{"ts": NOW - 60, "ok": True, "uptime_s": 900,
             "radios": [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55}]}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    assert view.wifi_quality_line(now=NOW).startswith("UNKNOWN")


def test_line_falls_back_to_the_newest_read_that_carries_counters(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 300, 5000, {"tx_ok": 1000, "tx_fail": 10, "temp_c": 58}),
            {"ts": NOW - 60, "ok": True, "uptime_s": 5840,
             "radios": [{"band": "2.4", "channel": 13, "freq_ghz": 2.472, "noise_dbm": -55}]}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert "since boot" in line and "read 300 s ago" in line, line


def test_line_names_a_band_whose_counters_are_missing(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [{"ts": NOW - 60, "ok": True, "uptime_s": 900,
             "radios": [radio("2.4", {"tx_ok": 1000, "tx_fail": 10}),
                        {"band": "5", "channel": 40, "freq_ghz": 5.2, "noise_dbm": -56}]}]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert "2.4 GHz last hour UNKNOWN, 1.0% failed since boot" in line, line
    assert "5 GHz transmission counters UNKNOWN (missing from the newest read)" in line, line


def test_line_names_a_band_that_vanished_from_the_newest_read(tmp_path, monkeypatch):
    # a row from before a silent radio was kept: the band is simply not there, and must not be silent
    rows = [{"ts": NOW - 60, "ok": True, "uptime_s": 900,
             "radios": [radio("2.4", {"tx_ok": 1000, "tx_fail": 10, "tx_per": 1.0})]}]
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=NOW)
    assert "2.4 GHz last hour UNKNOWN, 1.0% failed since boot" in line, line
    assert "5 GHz transmission counters UNKNOWN (radio missing from the newest read)" in line, line


def test_line_is_unknown_and_stale_for_an_old_read(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - view.STALE_ROUTER_S - 60, 5000, {"tx_ok": 1000, "tx_fail": 10})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert line.startswith("UNKNOWN") and line.endswith("STALE"), line


def test_a_reboot_leaves_the_last_hour_rate_unknown(tmp_path, monkeypatch):
    log = tmp_path / "router.jsonl"
    import json
    rows = [router_row(NOW - 3000, 10000, {"tx_ok": 1000, "tx_fail": 10}),
            router_row(NOW - 60, 200, {"tx_ok": 20, "tx_fail": 1})]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=NOW)
    assert "since boot" in line and "last hour UNKNOWN" in line, line


USUAL_NOW = NOW + 1200.0  # twenty minutes past the clock hour, so "last hour" and the completed hours differ


def counter_history(now, hours, share, step=300, gap=None):
    """Router reads with cumulative counters at `step`, each band failing `share(t, now)` of its sends.

    `gap` is an optional (lo, hi) span with no reads at all, the shape of a producer that stopped.
    """
    rows, c24, c5 = [], {"tx_ok": 0, "tx_fail": 0}, {"tx_ok": 0, "tx_fail": 0}
    t, uptime = now - hours * 3600, 100000.0
    while t <= now:
        if gap is None or not (gap[0] <= t <= gap[1]):
            for counters in (c24, c5):
                sends = 1000
                failed = int(sends * share(t, now))
                counters["tx_ok"] += sends - failed
                counters["tx_fail"] += failed
            rows.append(router_row(t, uptime, dict(c24, temp_c=59), dict(c5)))
        t += step
        uptime += step
    return rows


def write_rows(tmp_path, monkeypatch, rows):
    import json
    log = tmp_path / "router.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)


def test_narrow_pane_keeps_the_bad_hour_verdict_before_the_lifetime_share(tmp_path, monkeypatch):
    # Live 2026-12-14 09:13Z at 80x24: the band row read "12.3% of attempts failed
    # since boot …" -- the lifetime share -- while "worse than usual for at least 2 h"
    # was cut. _value_first keeps the shortest clauses first, so the order in the text
    # is what decides: the hour and its verdict must come before the lifetime share,
    # and the verdict must be short enough to survive 80 columns (the old 45-char one
    # did not; "much worse 1h+ (usual 5.0%)" is 29).
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.25 if t >= now - 3900 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert line.index("% last") < line.index("% failed since boot"), line
    row = "  WI-FI QUALITY " + line
    for width in (80, 120, 192):
        short = view._value_first(row, width)
        assert "worse 1h+" in short and "(usual 5.0%)" in short, (width, short)
    # The since-boot share survives as soon as the budget fits verdict +
    # share (120 cols): the 30-char "of attempts failed" clause was dropped
    # whole beside a verdict at every narrow width (live 2026-12-14 12:36Z,
    # 2.4 GHz showed "worse (usual 12.5%) …" with no 12.5% since-boot share
    # while the calm 5 GHz row kept its). At 80 cols verdict+share need
    # 48 chars against a 35-char budget, so the verdict correctly wins.
    for width in (120, 192):
        short = view._value_first(row, width)
        assert "failed since boot" in short, (width, short)


def test_narrow_pane_keeps_the_sustained_verdict_beside_the_run_note(tmp_path, monkeypatch):
    # Live 2026-12-24 23:34Z at 80 columns: the run note sat inside the verdict's
    # parenthetical, so the whole clause was 105 chars and _value_first dropped it;
    # the 5 GHz row read "24.2% last 52 min, 10.5% failed since boot …" with no
    # "much worse". The short verdict must survive at 80 and 120 columns and the
    # run note must be detail that returns when the pane is wide enough.
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.25 if t >= now - 5 * 3600 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    row = "  WI-FI QUALITY " + line
    for width in (80, 120, 192):
        short = view._value_first(row, width)
        assert "much worse 5h+ (usual 5.0%)" in short, (width, short)
    assert "run above it for at least 5 h" not in view._value_first(row, 80)
    assert "median of 11 measured hours 5.0%" in view._value_first(row, 192)


def test_a_bad_hour_is_named_much_worse_than_its_own_usual(tmp_path, monkeypatch):
    # ten hours at 5% (one of them a hole, so a gap is not read as a calm 0%), the last 65 min at 25%
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.25 if t >= now - 3900 else 0.05,
                           gap=(USUAL_NOW - 6 * 3600, USUAL_NOW - 4 * 3600))
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "25.0% last" in line, line
    # the flagged hour is named with its own usual; the duration clause is covered by the tests below
    assert ", much worse" in line and "(usual 5.0%)" in line, line


def test_a_typical_hour_says_about_usual(tmp_path, monkeypatch):
    rows = counter_history(USUAL_NOW, 12, lambda t, now: 0.14)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert ", about usual" in line, line
    assert "usual" not in line.split(", about usual")[1], line
    # The verdict is a comparison, so it outranks the since-boot share at 80 columns too:
    # live 2026-12-24 23:34Z the calm band kept only "28.4% failed since boot" and lost
    # "about usual", a raw rate with no judgement.
    short = view._value_first("  WI-FI QUALITY " + line, 80)
    assert "about usual" in short, short


def test_without_completed_hours_there_is_no_usual_yet(tmp_path, monkeypatch):
    rows = counter_history(USUAL_NOW, 0.25, lambda t, now: 0.30)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert ", no usual yet" in line, line
    assert "worse" not in line, line


def test_a_quiet_band_needs_the_points_above_and_not_only_the_ratio():
    # 5 GHz is usually around 1.5%; triple that is 4.5%, still noise on a quiet band
    assert view.wifi_usuality(4.5, [1.5, 1.6, 1.4]) == ", about usual"
    # but a share far above it is named, with the usual it is compared against
    assert view.wifi_usuality(16.0, [1.5, 1.6, 1.4]) == ", much worse (usual 1.5%)"


def test_a_multi_hour_bad_streak_names_its_age(tmp_path, monkeypatch):
    # Twelve hours at 5%, the last five at 25%: five completed hours cleared the same much-worse bar.
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.25 if t >= now - 5 * 3600 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    # The run baseline is named with its length and the 24 h median beside it (de59e2b13).
    assert (", much worse 5h+ (usual 5.0%), the band has run above it "
            "for at least 5 h, median of 11 measured hours 5.0%") in line, line


def test_a_one_hour_worse_blip_has_no_duration(tmp_path, monkeypatch):
    # 11% against 5% clears 'worse' but not 'much worse'; only the current hour is elevated.
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.11 if t >= now - 3600 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert ", worse (usual 5.0%)" in line, line


def test_line_shows_the_attempt_rate_the_share_divides(tmp_path, monkeypatch):
    # The failed share is failures / attempts, so a radio that goes quiet can fall to its
    # usual share with less load, not less trouble (live 2026-12-25 01Z: 5 GHz fell from ~21%
    # to 9.5% while successful transmissions fell from ~4700 to 164 per minute). The attempt
    # rate rides beside the share: 60600 attempts over 2940 s is 21 sends/s.
    rows = [router_row(NOW - 3000, 5000, {"tx_ok": 100000, "tx_fail": 3000}),
            router_row(NOW - 60, 7940, {"tx_ok": 160000, "tx_fail": 3600, "temp_c": 61})]
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=NOW).split("\n")[0]
    assert "1.0% last 49 min" in line and "21 sends/s" in line, line


def test_a_quiet_band_reports_its_low_attempt_rate_beside_a_calm_share(tmp_path, monkeypatch):
    # Same 5% failed share at two volumes: 1000 attempts per 300 s step is 3.3 sends/s, while
    # 200 attempts per step is 0.7 sends/s. A calm share on a nearly silent band must not read
    # like the same calm on a busy one.
    def counter_volume(now, hours, sends_per_step):
        rows, c24, c5 = [], {"tx_ok": 0, "tx_fail": 0}, {"tx_ok": 0, "tx_fail": 0}
        t, uptime = now - hours * 3600, 100000.0
        while t <= now:
            for counters in (c24, c5):
                failed = int(sends_per_step * 0.05)
                counters["tx_ok"] += sends_per_step - failed
                counters["tx_fail"] += failed
            rows.append(router_row(t, uptime, dict(c24, temp_c=59), dict(c5)))
            t += 300
            uptime += 300
        return rows

    write_rows(tmp_path, monkeypatch, counter_volume(USUAL_NOW, 12, 1000))
    busy = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "3.3 sends/s" in busy, busy
    write_rows(tmp_path, monkeypatch, counter_volume(USUAL_NOW, 12, 200))
    quiet = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "0.7 sends/s" in quiet, quiet


def test_narrow_pane_keeps_the_verdict_and_the_attempt_rate(tmp_path, monkeypatch):
    # Live shape 2026-12-25 02:39Z at 80 columns: "worse (usual 10.0%)" and the attempt rate
    # must both survive; the long run note and lifetime share may still be cut.
    rows = counter_history(USUAL_NOW, 12,
                           lambda t, now: 0.16 if t >= now - 3600 else 0.10)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    short = view._value_first("  WI-FI QUALITY " + line, 80)
    assert "worse (usual 10.0%)" in short and "3.3 sends/s" in short, short


def test_duration_counts_only_the_unbroken_run():
    # A calm hour inside the recent hours stops the count, even if older hours were bad.
    assert view.wifi_usuality(25.0, [25.0, 25.0] + [5.0] * 15) == \
        ", much worse 2h+ (usual 5.0%)"
    # A 'worse' hour counts a prior 'much worse' hour: the lower bar was cleared too.
    assert view.wifi_usuality(11.0, [25.0, 11.0] + [5.0] * 10) == \
        ", worse 2h+ (usual 5.0%)"


def test_a_run_beside_a_swinging_band_keeps_the_plain_median():
    # Live 2026-12-13: 5 GHz receive share swung 19-88% all day, so the median of the hours
    # before the run was one quiet hour (11.8%) and the line said "much worse than usual
    # (usual 11.8%; the band has run above it for at least 20 h)" -- a normal the band never
    # had. Only one of those 21 hours sat near 11.8%, so the run is not evidence of a change
    # and the plain median is used instead.
    earlier = [66.5, None, None, 73.0, 63.7, 82.7, 88.4, 54.9, 83.3, 42.5, 25.7, 22.7,
               46.4, 19.4, 44.6, 25.4, 20.0, 19.4, 20.3, 35.0, 49.8, 42.9, 11.8, None]
    assert not view._rested_before(sorted(h for h in earlier if h is not None), 11.8)
    # The nearest run that does rest on its baseline is still reported with its length.
    text = view.wifi_usuality(76.2, earlier, 32.0)
    assert "run above it for at least 20 h" not in text, text


def test_a_thirteen_hour_bad_run_does_not_become_its_own_usual():
    # Thirteen hours at 15% against eleven at 5%: the trailing median is 15%, so the old
    # comparison called the still-busy radio "about usual" and the streak vanished.
    text = view.wifi_usuality(15.2, [15.0] * 13 + [5.0] * 11, 6.0)
    assert ("much worse 13h+ (usual 5.0%), the band has run above it "
            "for at least 13 h, median of 24 measured hours 15.0%") in text, text


def test_a_whole_window_bad_uses_the_lifetime_share():
    text = view.wifi_usuality(15.2, [15.0] * 24, 6.0)
    assert ("worse 24h+ (usual 6.0% since boot), the band has run "
            "above it for at least 24 h, median of 24 measured hours 15.0%") in text, text


def test_a_hole_does_not_make_a_long_bad_run_its_own_usual():
    # The lifetime fallback must survive a producer gap: without it, all-bad known hours
    # become their own baseline and the pane says "about usual" while the radio stays busy.
    assert view.wifi_usuality(15.2, [15.0] * 10 + [None, None], 6.0) == \
        (", worse 10h+ (usual 6.0% since boot), the band has run "
         "above it for at least 10 h, median of 10 measured hours 15.0%")
    # The gap still stops the reported age at the newest unbroken run.
    text = view.wifi_usuality(15.2, [15.0] * 3 + [None, None] + [15.0] * 7, 6.0)
    assert text.startswith(", worse 3h+") and "12h+" not in text, text
    # The duration clause must not claim a longer unbroken run than the label before it.
    assert "run above it for at least 3 h" in text, text


def test_an_elevated_hour_still_counts_plain_worse_hours():
    # 16% against 5% is 'much worse'; the two 11% hours cleared only 'worse' but still
    # extend the age, which must grow rather than reset when the label changes level.
    text = view.wifi_usuality(16.0, [11.0, 11.0, 5.0, 5.0, 5.0], 5.0)
    assert "much worse 2h+ (usual 5.0%)" in text, text


def test_a_noisy_band_without_a_run_keeps_its_plain_median():
    rates = [10.8, 13.5, 13.2, 16.1, 10.3, 15.8, 14.3, 14.8] + [14.0] * 16
    assert view.wifi_usuality(10.8, rates, 14.2) == ", about usual"


def test_a_whole_window_bad_names_the_lifetime_baseline(tmp_path, monkeypatch):
    rows = counter_history(USUAL_NOW, 50,
                           lambda t, now: 0.25 if t >= now - 26 * 3600 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "for at least 24 h" in line and "since boot" in line, line


def test_streak_stops_at_a_missing_clock_hour(tmp_path, monkeypatch):
    rows = counter_history(USUAL_NOW, 16,
                           lambda t, now: 0.25 if t >= now - 10 * 3600 else 0.05,
                           gap=(USUAL_NOW - 6 * 3600, USUAL_NOW - 4 * 3600))
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).splitlines()[0]
    assert "much worse 3h+" in line, line
    assert "9h+" not in line, line


def test_sparse_hours_do_not_invent_a_usual(tmp_path, monkeypatch):
    rows = counter_history(USUAL_NOW, 8, lambda t, now: 0.25, step=1200)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).splitlines()[0]
    assert "no usual yet" in line, line


def rx_history(now, hours, share, step=300):
    """Router reads whose 2.4 GHz receive counters arrive `share(t, now)` of frames garbled."""
    rows, rx = [], {"rx_ok": 0, "rx_crc": 0}
    t, uptime = now - hours * 3600, 0.0  # counters start at boot, so uptime dates the lifetime rate
    while t <= now:
        received = 1000
        bad = int(received * share(t, now))
        rx["rx_ok"] += received - bad
        rx["rx_crc"] += bad
        rows.append(router_row(t, uptime, dict(rx, tx_ok=100000, tx_fail=100), {"tx_ok": 1000, "tx_fail": 0}))
        t += step
        uptime += step
    return rows


def test_a_garbled_hour_is_named_against_its_own_usual(tmp_path, monkeypatch):
    # ten hours arriving 5% garbled, the last 65 min 30%: the share alone hid this behind a bare number
    rows = rx_history(USUAL_NOW, 12, lambda t, now: 0.30 if t >= now - 3900 else 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "received frames with errors 30.0% last hour" in line, line
    # compared on the rejected rate (frames/s), not the share: 1.0/s against its 0.2/s usual
    assert "much worse" in line and "(usual 0.2/s)" in line, line


def test_an_ordinary_garbled_hour_says_about_usual(tmp_path, monkeypatch):
    rows = rx_history(USUAL_NOW, 12, lambda t, now: 0.32)
    write_rows(tmp_path, monkeypatch, rows)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "about usual" in line.split("received frames with errors")[1], line


def test_a_quiet_hour_raises_the_share_without_raising_the_rejected_rate(tmp_path, monkeypatch):
    # Same rejected-frame rate all day, then the household's good traffic mostly stops for the
    # last 65 min: the CRC share jumps 5% -> 20%, but the radio is rejecting fewer frames, not
    # more. The usuality verdict must follow the rejected rate, or a quiet hour reads as a
    # worse band (network/wifi-crc-volume-2026-12-19.md).
    import json
    rows, rx = [], {"rx_ok": 0, "rx_crc": 0}
    t, uptime = USUAL_NOW - 12 * 3600, 0.0
    while t <= USUAL_NOW:
        quiet = t >= USUAL_NOW - 3900
        received = 100 if quiet else 1000
        bad = int(received * (0.20 if quiet else 0.05))
        rx["rx_ok"] += received - bad
        rx["rx_crc"] += bad
        rows.append(router_row(t, uptime, dict(rx, tx_ok=100000, tx_fail=100), {"tx_ok": 1000, "tx_fail": 0}))
        t += 300
        uptime += 300
    log = tmp_path / "router.jsonl"
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    monkeypatch.setattr(view, "ROUTER_LOG", log)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "received frames with errors 20.0% last hour" in line, line
    assert "about usual" in line.split("received frames with errors")[1], line


def test_a_garbled_band_says_its_clients_answer_when_they_do(tmp_path, monkeypatch):
    # The band arrived 60% garbled all day while the household client on it answered
    # cleanly: the CRC share counts frames from every network on the channel, so the
    # band's own client answer is the evidence a reader weighs beside it.
    rows = rx_history(USUAL_NOW, 12, lambda t, now: 0.60)
    write_rows(tmp_path, monkeypatch, rows)
    devices = tmp_path / "devices.jsonl"
    import json
    devices.write_text(json.dumps({"ts": USUAL_NOW - 30, "devices": {
        "iPad-Rozalia": {"ok": True, "avg_ms": 30.0, "loss_pct": 2.0, "radio": "2.4 GHz -30 dBm"}}}) + "\n")
    monkeypatch.setattr(view, "DEVICES_LOG", devices)
    line = view.wifi_quality_line(now=USUAL_NOW).split("\n")[0]
    assert "received frames with errors 60.0% last hour" in line, line
    assert line.count("but this band's clients answer") == 1, line


def test_a_garbled_band_with_a_lossy_client_does_not_claim_its_clients_answer(tmp_path, monkeypatch):
    rows = rx_history(USUAL_NOW, 12, lambda t, now: 0.60)
    write_rows(tmp_path, monkeypatch, rows)
    devices = tmp_path / "devices.jsonl"
    import json
    devices.write_text(json.dumps({"ts": USUAL_NOW - 30, "devices": {
        "iPad-Rozalia": {"ok": True, "avg_ms": 300.0, "loss_pct": 80.0, "radio": "2.4 GHz -30 dBm"}}}) + "\n")
    monkeypatch.setattr(view, "DEVICES_LOG", devices)
    line = view.wifi_quality_line(now=USUAL_NOW)
    assert "but this band's clients answer" not in line, line


def test_a_garbled_band_with_no_device_read_makes_no_client_claim(tmp_path, monkeypatch):
    rows = rx_history(USUAL_NOW, 12, lambda t, now: 0.60)
    write_rows(tmp_path, monkeypatch, rows)
    monkeypatch.setattr(view, "DEVICES_LOG", tmp_path / "missing.jsonl")
    line = view.wifi_quality_line(now=USUAL_NOW)
    assert "received frames with errors" in line and "clients answer" not in line, line


def band_history(now, hours, share24, share5, step=300):
    """Router reads with cumulative counters; each band fails its own share of sends."""
    rows, c24, c5 = [], {"tx_ok": 0, "tx_fail": 0}, {"tx_ok": 0, "tx_fail": 0}
    t, uptime = now - hours * 3600, 100000.0
    while t <= now:
        for counters, share in ((c24, share24), (c5, share5)):
            sends = 1000
            failed = int(sends * share(t, now))
            counters["tx_ok"] += sends - failed
            counters["tx_fail"] += failed
        rows.append(router_row(t, uptime, dict(c24), dict(c5)))
        t += step
        uptime += step
    return rows


def test_quality_detector_reds_a_sustained_much_worse_5ghz_run(tmp_path, monkeypatch):
    # 5 GHz runs 30% failed against a 5% usual for the last two completed hours and now.
    def share5(t, now):
        age_h = (now - t) / 3600.0
        return 0.30 if age_h < 3.0 else 0.05
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 2, msg
    assert "5 GHz" in msg and "much worse than usual 5.0%" in msg and "h+" in msg, msg
    assert "2.4 GHz" in msg and "about usual" in msg, msg


def test_quality_detector_green_on_a_steady_band(tmp_path, monkeypatch):
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, lambda t, now: 0.05)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 0, msg
    assert "2.4 GHz" in msg and "5 GHz" in msg and "about usual" in msg, msg


def test_quality_detector_green_on_one_bad_hour(tmp_path, monkeypatch):
    # Only the current rolling hour is bad: a single hour is a blip, not a sustained run.
    def share5(t, now):
        return 0.30 if (now - t) < 1200.0 else 0.05
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 0, msg


def test_quality_detector_green_on_a_band_with_no_usual_yet(tmp_path, monkeypatch):
    rows = band_history(USUAL_NOW, 1, lambda t, now: 0.05, lambda t, now: 0.30)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 0, msg
    assert "no usual yet" in msg, msg


def test_quality_detector_unknown_on_a_stale_read(tmp_path, monkeypatch):
    rows = band_history(USUAL_NOW - view.STALE_ROUTER_S - 60, 30,
                        lambda t, now: 0.05, lambda t, now: 0.30)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 3, msg
    assert "min old" in msg, msg


def test_quality_detector_unknown_when_a_band_has_no_counters(tmp_path, monkeypatch):
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, lambda t, now: 0.05)
    rows[-1]["radios"] = [rows[-1]["radios"][0]]
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 3, msg
    assert "5 GHz transmission counters missing" in msg, msg


def test_quality_detector_keeps_red_while_a_sustained_run_is_still_worse(tmp_path, monkeypatch):
    # Live 2026-12-25 04:34Z: completed hours 21% (much worse) then 11% (worse) against a 5%
    # usual, current rolling hour 11% (worse, under the much-worse bar). The band had run
    # elevated for hours, so a merely-worse rolling hour must not clear the alarm.
    def share5(t, now):
        age_h = (now - t) / 3600.0
        if age_h <= 1.0 / 3.0:
            return 0.11
        if age_h <= 1.0 + 1.0 / 3.0:
            return 0.11
        if age_h <= 2.0 + 1.0 / 3.0:
            return 0.21
        return 0.05
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 2, msg
    assert "5 GHz" in msg and "worse than usual 5.0%" in msg and "h+" in msg, msg


def test_quality_detector_reports_the_unbroken_run_not_hours_before_a_hole(tmp_path, monkeypatch):
    # Live 2026-12-25 05:25Z: 5 GHz ran ~21% across a hole three hours back; the baseline
    # bridges holes for its median, while the duration a reader sees must stop at the hole,
    # matching the window's "worse 3h+".
    def share5(t, now):
        age_h = (now - t) / 3600.0
        return 0.21 if age_h <= 10.0 else 0.05

    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    # remove the clock hour three back (age 3.333-4.333 h) to make an unmeasured hole
    rows = [r for r in rows if not (3.34 < (USUAL_NOW - r["ts"]) / 3600.0 < 4.33)]
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 2, msg
    assert "5 GHz" in msg and "for 3h+" in msg and "for 9h+" not in msg, msg


def test_quality_detector_clears_on_a_calm_hour_after_a_run(tmp_path, monkeypatch):
    def share5(t, now):
        age_h = (now - t) / 3600.0
        return 0.21 if 1.0 < age_h <= 3.0 else 0.05
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 0, msg
    assert "about usual" in msg, msg


def test_quality_detector_green_when_a_run_is_only_worse_never_much(tmp_path, monkeypatch):
    def share5(t, now):
        age_h = (now - t) / 3600.0
        return 0.11 if age_h <= 3.0 else 0.05
    rows = band_history(USUAL_NOW, 30, lambda t, now: 0.05, share5)
    write_rows(tmp_path, monkeypatch, rows)
    code, msg = view.wifi_quality_state(now=USUAL_NOW)
    assert code == 0, msg
    assert "worse" in msg and "much worse" not in msg, msg

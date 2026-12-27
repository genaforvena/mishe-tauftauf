from mishe_tauftauf.redmi10_stream import SENSE_ID, TAIL_BYTES, _age_text, parse_row, read_redmi10_stream

NOW = 1793964600.0


def write(tmp_path, lines):
    import os

    path = tmp_path / "redmi10.observations.log"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    os.utime(path, (NOW, NOW))
    return path


def test_parse_row_reads_kind_and_fields_including_leading_key_value():
    row = parse_row("460706 1793964577 wifi_link_rssi_dbm=-56 source=androidbody_wifi_api")
    assert row == {"epoch": 1793964577.0, "kind": "", "fields": {"wifi_link_rssi_dbm": "-56",
                                                                 "source": "androidbody_wifi_api"}}
    assert parse_row("garbage") is None
    assert parse_row("1 notanumber light lux=3") is None

def test_age_text_bands_to_days_at_48h_like_the_map():
    assert _age_text(30 * 3600) == "30 h"
    assert _age_text(49 * 3600) == "2.0d"
    assert _age_text(30 * 86400) == "30.0d"


def test_fresh_stream_reports_last_lux_battery_and_rssi(tmp_path):
    path = write(tmp_path, [
        "1 1793964500 light lux=10.0 accuracy=3",
        "2 1793964577 battery level=1.0 charging=true",
        "3 1793964578 wifi_link_rssi_dbm=-56 source=androidbody_wifi_api",
        "4 1793964595 light lux=53.0 accuracy=3",
    ])
    out = read_redmi10_stream(path, now=NOW)
    assert out["id"] == SENSE_ID and out["state"] == "verified"
    assert out["values"]["lux"] == {"value": 53.0, "epoch": 1793964595.0}
    assert out["values"]["battery"]["charging"] is True
    assert out["values"]["wifi_rssi_dbm"]["value"] == -56.0
    assert "lux=53" in out["sample"] and "battery=1 charging=yes" in out["sample"]
    assert out["source"] == str(path)


def test_stale_stream_is_unknown_and_values_are_history_only(tmp_path):
    path = write(tmp_path, ["1 1793964000 light lux=53.0 accuracy=3"])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "unknown"
    assert "history" in out and "values" not in out
    assert "stale" in out["sample"]


def test_missing_log_and_empty_tail_are_unknown(tmp_path):
    missing = read_redmi10_stream(tmp_path / "absent.log", now=NOW)
    assert missing["state"] == "unknown" and "unreadable" in missing["sample"]
    empty = write(tmp_path, ["not a row", "also not"])
    assert read_redmi10_stream(empty, now=NOW)["state"] == "unknown"


def test_fresh_rows_without_any_quantity_stay_unknown(tmp_path):
    path = write(tmp_path, ["1 1793964599 ble_scan_state windows=0 phase=none"])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "unknown" and "no current lux" in out["sample"]


def test_partial_first_line_of_large_tail_is_dropped(tmp_path):
    filler = "9 1793900000 ble_scan_state windows=0 " + "x" * 200
    path = write(tmp_path, [filler] * 400 + ["10 1793964599 light lux=7.5 accuracy=3"])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified" and out["values"]["lux"]["value"] == 7.5


def test_reader_does_not_write_the_log_it_reads(tmp_path):
    import os
    path = write(tmp_path, [
        "1 1793964595 light lux=12.5 accuracy=3",
        "2 1793964598 battery level=0.8 charging=true",
        "3 1793964599 wifi_link_rssi_dbm=-52 source=androidbody_wifi_api",
    ])
    os.chmod(path, 0o444)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified"
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


def test_reads_live_log_without_writing(tmp_path):
    from mishe_tauftauf.redmi10_stream import DEFAULT_LOG
    import os
    if not DEFAULT_LOG.exists():
        import pytest
        pytest.skip("live Redmi10 stream not present on this host")
    # The phone body appends to the live log every few seconds, so an mtime comparison on it races
    # the writer (2026-12-20: mtime moved 6 s between the two stats, failing release 63b748f9), and
    # its freshness changes with the phone's clock, which no assertion here controls. This test only
    # checks the no-write property on the live bytes: the reader cannot write or truncate the
    # read-only copy, and a write it attempted would raise EACCES rather than be caught by a
    # comparison after the fact. Freshness and values are pinned by the fixture tests above.
    # Only the tail the reader actually inspects (TAIL_BYTES is 64 KiB) is copied. The live log is
    # hundreds of MB and grows without bound; copying and reading the whole file held ~700 MB of
    # anonymous bytes plus page cache inside a 1.5 GiB-high wake cgroup, and the 2026-12-27 08:33Z
    # delivery check stalled in read_bytes here before timing out at 1500 s.
    tail_bytes = 4 * TAIL_BYTES
    size = DEFAULT_LOG.stat().st_size
    with open(DEFAULT_LOG, "rb") as handle:
        handle.seek(max(0, size - tail_bytes))
        data = handle.read()
    if size > tail_bytes and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    copy = tmp_path / "redmi10.observations.log"
    copy.write_bytes(data)
    os.chmod(copy, 0o444)
    before = (copy.read_bytes(), copy.stat().st_mtime_ns)
    out = read_redmi10_stream(copy, now=__import__("time").time())
    assert out["sample"]
    assert (copy.read_bytes(), copy.stat().st_mtime_ns) == before


def test_partially_appended_final_row_is_not_read_as_current(tmp_path):
    path = tmp_path / "redmi10.observations.log"
    path.write_text("1 1793964500 light lux=10.0 accuracy=3\n2 1793964595 light lux=5", encoding="utf-8")
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified"
    assert out["values"]["lux"] == {"value": 10.0, "epoch": 1793964500.0}
    assert out["last_row_epoch"] == 1793964500.0


def test_non_finite_row_epoch_is_not_a_row(tmp_path):
    assert parse_row("1 nan light lux=3") is None
    assert parse_row("1 inf light lux=3") is None
    path = write(tmp_path, ["1 1793964599 light lux=2.0 accuracy=3", "2 nan light lux=99"])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified" and out["values"]["lux"]["value"] == 2.0


def test_row_without_numeric_sequence_is_not_a_row(tmp_path):
    assert parse_row("bad 1793964599 light lux=99") is None
    assert parse_row("-3 1793964599 light lux=99") is None
    path = write(tmp_path, ["bad 1793964599 light lux=99", "1 1793964599 light lux=2.0 accuracy=3"])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified" and out["values"]["lux"]["value"] == 2.0


def test_old_quantity_is_history_even_when_another_kind_is_fresh(tmp_path):
    path = write(tmp_path, [
        "1 1793964000 light lux=53.0 accuracy=3",
        "2 1793964599 ble_scan_state windows=0 phase=none",
        "3 1793964598 wifi_link_rssi_dbm=-60 source=androidbody_wifi_api",
    ])
    out = read_redmi10_stream(path, now=NOW)
    assert out["state"] == "verified"
    assert "lux" not in out["values"] and "lux" in out["history"]
    assert "lux=" not in out["sample"] and "no current lux" in out["sample"]
    assert out["values"]["wifi_rssi_dbm"]["value"] == -60.0


def test_live_file_corrects_phone_clock_lag_per_run(tmp_path):
    import os

    now = 1_795_952_000.0
    for lag in (140, 170):
        log = tmp_path / f"lag-{lag}.log"
        log.write_text(
            f"1 {int(now - lag)} light lux=12.5\n"
            f"2 {int(now - lag + 5)} battery level=0.88 charging=false\n"
            f"3 {int(now - lag + 5)} wifi_link_rssi_dbm=-44\n",
            encoding="utf-8",
        )
        os.utime(log, (now - 1, now - 1))
        out = read_redmi10_stream(log, now=now)
        assert out["state"] == "verified"
        assert out["values"]["lux"]["value"] == 12.5
        assert out["raw_row_age_s"] == lag - 5
        assert out["row_age_s"] == 1.0
        assert out["phone_stamp_lag_s"] == lag - 6


def test_clock_correction_preserves_per_quantity_age(tmp_path):
    import os

    now = 1_795_952_000.0
    log = tmp_path / "lag-quantity.log"
    log.write_text(
        f"1 {int(now - 340)} light lux=12.5\n"
        f"2 {int(now - 145)} ble_scan_state windows=0 phase=none\n"
        f"3 {int(now - 140)} battery level=0.88 charging=false\n"
        f"4 {int(now - 140)} wifi_link_rssi_dbm=-44\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 1, now - 1))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "verified"
    assert "lux" not in out["values"] and "lux" in out["history"]
    assert out["values"]["wifi_rssi_dbm"]["value"] == -44.0


def test_lagging_single_old_row_is_not_enough_to_prove_live_cadence(tmp_path):
    import os

    now = 1_795_952_000.0
    log = tmp_path / "single-old.log"
    log.write_text(f"1 {int(now - 140)} light lux=12.5\n", encoding="utf-8")
    os.utime(log, (now - 1, now - 1))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown"
    assert "2 min old" in out["sample"] and "file written 1 s ago" in out["sample"]


def test_implausible_phone_clock_lag_stays_unknown(tmp_path):
    import os

    now = 1_795_952_000.0
    log = tmp_path / "implausible-lag.log"
    log.write_text(
        f"1 {int(now - 705)} light lux=12.5\n"
        f"2 {int(now - 700)} battery level=0.88 charging=false\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 1, now - 1))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown" and "history" in out


def test_future_dated_phone_rows_stay_unknown(tmp_path):
    import os

    now = 1_795_952_000.0
    log = tmp_path / "future.log"
    log.write_text(
        f"1 {int(now + 140)} light lux=12.5\n"
        f"2 {int(now + 145)} battery level=0.88 charging=false\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 1, now - 1))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown" and "future-dated" in out["sample"]


def test_dead_file_says_how_long_since_last_write(tmp_path):
    import os

    now = 1_795_952_000.0
    log = tmp_path / "dead.log"
    log.write_text(
        f"1 {int(now - 4000)} light lux=12.5\n"
        f"2 {int(now - 3995)} battery level=0.88 charging=false\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 3900, now - 3900))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown"
    assert "file written 65 min ago" in out["sample"]


def test_stopped_log_leads_with_wall_clock_not_phone_stamp(tmp_path):
    """A stopped log's two ages differ by the standing phone-clock skew. The reader
    must name the host-measured write age as the outage, not the inflated stamp."""
    import os

    now = 1_795_952_000.0
    log = tmp_path / "stopped.log"
    log.write_text(
        f"1 {int(now - 318)} light lux=12.5\n"
        f"2 {int(now - 318)} battery level=0.88 charging=false\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 164, now - 164))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown"
    assert out["sample"].startswith("stream stopped: file written 2 min ago")
    assert "newest phone stamp 5 min old" in out["sample"]
    assert "offset unmeasured" in out["sample"]
    assert "future-dated" not in out["sample"]
    assert out["file_write_age_s"] == 164


def test_freshly_written_old_row_still_says_stale_not_stopped(tmp_path):
    """Same 140 s stamp as the unproven-cadence case, but the log was written 1 s
    ago: the reader must not claim the log stopped."""
    import os

    now = 1_795_952_000.0
    log = tmp_path / "stale-live.log"
    log.write_text(
        f"1 {int(now - 140)} light lux=12.5\n"
        f"2 {int(now - 140)} battery level=0.88 charging=false\n",
        encoding="utf-8",
    )
    os.utime(log, (now - 1, now - 1))
    out = read_redmi10_stream(log, now=now)
    assert out["state"] == "unknown"
    assert out["sample"].startswith("stream stale: newest phone stamp 2 min old")
    assert "file written 1 s ago" in out["sample"]
    assert "stopped" not in out["sample"]

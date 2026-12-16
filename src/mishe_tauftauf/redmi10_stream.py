"""Read-only freshness and last-value reading of the Redmi10 observation stream.

The phone body appends one row per observation to a log file the host can read.
This reader only reads the tail of that file. It never writes, never starts or
signals the body, and never touches the perception unit. Each row is
``<seq> <phone_epoch_s> <kind> <key=value ...>``.

Validity: the freshness of the stream is the age of its newest row. A raw phone-stamp age within
MAX_ROW_AGE_S is already usable without checking file liveness. Outside that window, when the phone
clock is demonstrably behind a live log, the per-run host write-time lag corrects that age; missing
cadence, a stopped log or implausible skew remains UNKNOWN. Last values from an UNKNOWN stream are
kept only as labelled history, never as current readings.
"""
from __future__ import annotations

import os
from pathlib import Path

from .redmi10_stream_text import decode_tail, parse_number, parse_row

SENSE_ID = "sense.body.redmi10.stream"
DEFAULT_LOG = Path("/home/mesh-home/android-body/.mishe-tauftauf/body/queues/redmi10.observations.log")
TAIL_BYTES = 65536
MAX_ROW_AGE_S = 120.0
MAX_PHONE_LAG_S = 600.0


def _age_text(age_s: float) -> str:
    """Age in the map's bands (tools/map_tiles.py ``_age_text``): seconds under
    two minutes, minutes under two hours, hours under 48 h, days beyond. Raw
    seconds for a multi-hour phone stall are unreadable beside the map's ``3 h``.
    """
    seconds = abs(float(age_s))
    if seconds < 120:
        return "%d s" % seconds
    if seconds < 7200:
        return "%d min" % (seconds // 60)
    if seconds < 48 * 3600:
        return "%d h" % (seconds // 3600)
    return "%.1fd" % (seconds / 86400)
def _tail_lines(path: Path, limit: int = TAIL_BYTES) -> list[str]:
    """Complete lines from the last ``limit`` bytes of the log."""
    with open(path, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        start = max(0, size - limit)
        handle.seek(start)
        return decode_tail(handle.read(), at_file_start=start == 0)


def _last_values(rows: list[dict]) -> dict[str, object]:
    """Newest value per quantity, each with the row epoch it came from."""
    last: dict[str, object] = {}
    for row in rows:
        kind, fields, epoch = row["kind"], row["fields"], row["epoch"]
        if kind == "light" and (lux := parse_number(fields.get("lux"))) is not None:
            last["lux"] = {"value": lux, "epoch": epoch}
        elif kind == "battery":
            level = parse_number(fields.get("level"))
            charging = fields.get("charging")
            if level is not None and charging in ("true", "false"):
                last["battery"] = {"level": level, "charging": charging == "true", "epoch": epoch}
        elif "wifi_link_rssi_dbm" in fields:
            if (rssi := parse_number(fields.get("wifi_link_rssi_dbm"))) is not None:
                last["wifi_rssi_dbm"] = {"value": rssi, "epoch": epoch}
    return last


def live_clock_lag(path: Path | str, epochs: list[float], newest: float,
                   now: float) -> tuple[float | None, float | None]:
    """Return (phone stamp lag, file write age) only with live cadence evidence.

    Both readers of this phone log use the same correction: without it a phone
    whose clock runs behind the host reads as a dead stream even while it is
    appending rows. A lag is accepted only with a recent file write, two row
    stamps no more than MAX_ROW_AGE_S apart and a nonnegative lag within
    MAX_PHONE_LAG_S.
    """
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return None, None
    write_age = now - mtime
    lag = mtime - newest
    unique = sorted(set(epochs))
    cadence = len(unique) >= 2 and 0 <= unique[-1] - unique[-2] <= MAX_ROW_AGE_S
    if abs(write_age) > MAX_ROW_AGE_S or not cadence or not 0 <= lag <= MAX_PHONE_LAG_S:
        return None, write_age
    return lag, write_age


def read_redmi10_stream(path: Path | str = DEFAULT_LOG, *, now: float) -> dict[str, object]:
    """Stream freshness plus the newest lux, battery and Wi-Fi RSSI values.

    Returns a discovery-shaped observation. UNKNOWN when the log cannot be read,
    holds no parseable row, or its newest row is stale without trustworthy live
    phone-clock correction. ``row_age_s`` is the effective age; the uncorrected
    phone-stamp age remains available as ``raw_row_age_s``.
    """
    base = {"id": SENSE_ID, "kind": "read", "source": str(path)}
    try:
        lines = _tail_lines(Path(path))
    except OSError as exc:
        return {**base, "state": "unknown", "sample": f"stream log unreadable: {exc.__class__.__name__}"}
    rows = [row for row in (parse_row(line) for line in lines) if row is not None]
    if not rows:
        return {**base, "state": "unknown", "sample": "no parseable row in the stream tail"}
    newest = max(row["epoch"] for row in rows)
    raw_age = now - newest
    last = _last_values(rows)
    lag: float | None = 0.0
    write_age = None
    if abs(raw_age) > MAX_ROW_AGE_S:
        lag, write_age = live_clock_lag(path, [row["epoch"] for row in rows], newest, now)
    age = raw_age - (lag or 0.0)
    timing = {"last_row_epoch": newest, "raw_row_age_s": round(raw_age, 1)}
    if lag is not None:
        timing.update(phone_stamp_lag_s=round(lag, 1), row_age_s=round(max(0.0, age), 1),
                      last_row_effective_epoch=newest + lag)
    if write_age is not None:
        timing["file_write_age_s"] = round(write_age, 1)
    if abs(age) > MAX_ROW_AGE_S:
        write_note = (f"file written {_age_text(write_age)} ago" if write_age is not None
                      else "file write time unreadable")
        if age < 0:
            # Phone stamp ahead of host: a clock problem, not a stopped log.
            sample = (f"stream future-dated: phone stamp {_age_text(raw_age)} ahead of host; "
                      f"{write_note}; last values are history only")
        elif write_age is not None and write_age > MAX_ROW_AGE_S:
            # The log itself stopped. Its phone stamp is not host time and no live cadence remains
            # to measure the offset, so name the wall-clock fact first and label the stamp as such.
            sample = (f"stream stopped: {write_note}; newest phone stamp {_age_text(raw_age)} old "
                      "(offset unmeasured); last values are history only")
        else:
            sample = (f"stream stale: newest phone stamp {_age_text(raw_age)} old; {write_note}; "
                      "last values are history only")
        return {**base, "state": "unknown", "sample": sample, "history": last, **timing}
    # Freshness is per quantity: a recent row of another kind must not make an old lux or battery value current.
    current = {name: value for name, value in last.items() if abs(now - value["epoch"] - (lag or 0.0)) <= MAX_ROW_AGE_S}
    history = {name: value for name, value in last.items() if name not in current}
    missing = [name for name in ("lux", "battery", "wifi_rssi_dbm") if name not in current]
    if len(missing) == 3:
        return {**base, "state": "unknown", "sample": "fresh rows carry no current lux, battery or Wi-Fi value",
                **timing, **({"history": history} if history else {})}
    parts = []
    if "lux" in current:
        parts.append(f"lux={current['lux']['value']:g}")
    if "battery" in current:
        battery = current["battery"]
        parts.append(f"battery={battery['level']:g} charging={'yes' if battery['charging'] else 'no'}")
    if "wifi_rssi_dbm" in current:
        parts.append(f"wifi_rssi={current['wifi_rssi_dbm']['value']:g}dBm")
    lag_note = f" (phone stamp lag {lag:.0f}s)" if lag else ""
    return {**base, "state": "verified",
            "sample": f"{' '.join(parts)} row_age={max(0.0, age):.0f}s{lag_note}"
                      + (f" (no current {', '.join(missing)})" if missing else ""),
            "values": current, **({"history": history} if history else {}),
            **timing, "row_age_s": round(max(0.0, age), 1)}

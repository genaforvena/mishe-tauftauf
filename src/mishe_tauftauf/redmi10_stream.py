"""Read-only freshness and last-value reading of the Redmi10 observation stream.

The phone body appends one row per observation to a log file the host can read.
This reader only reads the tail of that file. It never writes, never starts or
signals the body, and never touches the perception unit. Each row is
``<seq> <host_epoch_s> <kind> <key=value ...>``.

Validity: the freshness of the stream is the age of its newest row. A missing,
unreadable, unparseable or stale stream is UNKNOWN, and its last values are kept
only as labelled history, never as current readings.
"""
from __future__ import annotations

import os
from pathlib import Path

from .redmi10_stream_text import decode_tail, parse_number, parse_row

SENSE_ID = "sense.body.redmi10.stream"
DEFAULT_LOG = Path("/home/mesh-home/android-body/.mishe-tauftauf/body/queues/redmi10.observations.log")
TAIL_BYTES = 65536
MAX_ROW_AGE_S = 120.0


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


def read_redmi10_stream(path: Path | str = DEFAULT_LOG, *, now: float) -> dict[str, object]:
    """Stream freshness plus the newest lux, battery and Wi-Fi RSSI values.

    Returns a discovery-shaped observation. UNKNOWN when the log cannot be read,
    holds no parseable row, or its newest row is older than MAX_ROW_AGE_S.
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
    age = now - newest
    last = _last_values(rows)
    if age > MAX_ROW_AGE_S or age < -MAX_ROW_AGE_S:
        # Say whether the file is still being written: rows stamped behind the clock on a live
        # file are a different fault from a dead stream, and the window must tell them apart.
        try:
            write_age = f"; file written {now - os.stat(path).st_mtime:.0f}s ago"
        except OSError:
            write_age = "; file write time unreadable"
        return {**base, "state": "unknown",
                "sample": (f"stream stale or future-dated: newest row {age:.0f}s old{write_age}; "
                           "last values are history only"),
                "history": last, "last_row_epoch": newest}
    # Freshness is per quantity: a recent row of another kind must not make an old lux or battery value current.
    current = {name: value for name, value in last.items() if abs(now - value["epoch"]) <= MAX_ROW_AGE_S}
    history = {name: value for name, value in last.items() if name not in current}
    missing = [name for name in ("lux", "battery", "wifi_rssi_dbm") if name not in current]
    if len(missing) == 3:
        return {**base, "state": "unknown", "sample": "fresh rows carry no current lux, battery or Wi-Fi value",
                "last_row_epoch": newest, **({"history": history} if history else {})}
    parts = []
    if "lux" in current:
        parts.append(f"lux={current['lux']['value']:g}")
    if "battery" in current:
        battery = current["battery"]
        parts.append(f"battery={battery['level']:g} charging={'yes' if battery['charging'] else 'no'}")
    if "wifi_rssi_dbm" in current:
        parts.append(f"wifi_rssi={current['wifi_rssi_dbm']['value']:g}dBm")
    return {**base, "state": "verified",
            "sample": f"{' '.join(parts)} row_age={age:.0f}s"
                      + (f" (no current {', '.join(missing)})" if missing else ""),
            "values": current, **({"history": history} if history else {}),
            "last_row_epoch": newest, "row_age_s": round(age, 1)}

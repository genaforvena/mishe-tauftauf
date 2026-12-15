"""Parsing boundary for tools/rssi_fingerprint.py, tools/rssi_motion.py and
tools/rssi_table.py: ISO time, JSON reads, command line, observation-log lines.

Kept separate so the arithmetic consumers stay free of parsing sites; listed in
parsing-policy.json as a named adapter (see tools/check_parsing.py).
"""
import argparse
import datetime
import json
import re


_RSSI_OK = re.compile(r"^(\d+)\s+(\d+)\s+wifi_link_rssi_dbm=(-?\d+)\b")
_RSSI_NA = re.compile(r"^(\d+)\s+(\d+)\s+wifi_link_rssi_dbm\s+unavailable\s+reason=(\S+)")
_BLE_STATE = re.compile(r"^(\d+)\s+(\d+)\s+ble_scan_state\s+(.*)$")
_ROW_EPOCH = re.compile(r"^\d+\s+(\d+)\s")


def tail_lines(path, tail_bytes):
    """Last `tail_bytes` of `path` as lines; a mid-record first line is dropped."""
    import os
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        fh.seek(max(0, size - tail_bytes))
        data = fh.read()
    lines = data.decode("utf-8", "replace").splitlines()
    if size > tail_bytes and lines:
        lines = lines[1:]
    return lines


def row_epoch(line):
    """Second whitespace field of an observation line as int epoch, or None."""
    m = _ROW_EPOCH.match(line)
    return int(m.group(1)) if m else None


def parse_rssi_line(line):
    """(`value`, dbm, epoch) | (`unavailable`, reason, epoch) | None from one obs line."""
    m = _RSSI_OK.match(line)
    if m:
        return ("value", int(m.group(3)), int(m.group(2)))
    m = _RSSI_NA.match(line)
    if m:
        return ("unavailable", m.group(3), int(m.group(2)))
    return None


def parse_ble_line(line):
    """(epoch, body) from a ble_scan_state line, or None."""
    m = _BLE_STATE.match(line)
    return (int(m.group(2)), m.group(3)) if m else None


def parse_kv_fields(body):
    """`k=v` tokens of a ble_scan_state body as a dict."""
    return dict(f.split("=", 1) for f in body.split() if "=" in f)


def nonblank_lines(lines):
    return [ln for ln in lines if ln.strip()]


def parse_note3_row(line):
    """One Note3 sampler JSON row, or None when malformed."""
    try:
        return parse_json_line(line)
    except ValueError:
        return None


def parse_iso(s):
    t = datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")
    return t.replace(tzinfo=datetime.timezone.utc)


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _refuse_constant(name):
    raise ValueError(f"non-finite JSON constant {name}")


def parse_json_line(line):
    """One JSON-lines row (router log) -> the decoded object; raises ValueError when malformed.

    NaN, Infinity and -Infinity are refused: they are not JSON, and a non-finite
    ts or dbm would otherwise pass the type checks and corrupt the study.
    """
    return json.loads(line, parse_constant=_refuse_constant)


def parse_cli(argv, description, extra=None):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--site", required=True)
    p.add_argument("--now", help="ISO UTC time (testing); default host clock")
    p.add_argument("--log", help="Redmi10 observations log (default: the source named by rssi-table.json)")
    if extra is not None:
        extra(p)
    return p.parse_args(argv)


def parse_iso_offset(s):
    """Camera bucket start such as 2026-11-06T22:30:00+00:00 -> aware datetime."""
    return datetime.datetime.fromisoformat(s)


def parse_obs_line(line):
    """One Redmi10 observations log line -> (epoch, "rssi", dbm) | (epoch, "accel", (x, y, z)) | None.

    Only the two kinds the RSSI motion study reads; every other or malformed line is None.
    """
    if " wifi_link_rssi_dbm=" not in line and " acceleration x=" not in line:
        return None
    parts = line.split()
    try:
        epoch = int(parts[1])
        if parts[2].startswith("wifi_link_rssi_dbm="):
            return epoch, "rssi", int(parts[2].split("=", 1)[1])
        if parts[2] == "acceleration":
            xyz = {k: float(v) for k, v in (kv.split("=", 1) for kv in parts[3:6])}
            return epoch, "accel", (xyz["x"], xyz["y"], xyz["z"])
    except (IndexError, ValueError, KeyError):
        return None
    return None

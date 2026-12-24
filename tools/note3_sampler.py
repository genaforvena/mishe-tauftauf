#!/usr/bin/env python3
"""Per-minute derived sensor sampler for the Note3 (adb, read-only).

Reads `dumpsys sensorservice`, `dumpsys battery` and the `mWifiInfo` link line
over adb and appends one derived JSON row per sample. No audio, no frames and
no SSID/BSSID, nothing written on the phone. Freshness is measured against the
device's own /proc/uptime (same clock as the sensor event timestamps), never the
host clock.

Every row is written. A sensor that is missing, not active, or whose event is
older than MAX_AGE_S (or from the future beyond SKEW_S) is status=unknown with a
reason, never a repeated value.

Usage: note3_sampler.py [--count N] [--interval S] [--out PATH]
"""
import argparse
import json
import re
import subprocess
import sys
import time

SERIAL = "4d00553d61ab90b7"
MAX_AGE_S = 30.0
SKEW_S = 2.0
ADB_TIMEOUT_S = 20

# sensorservice header line -> label. Values are the first floats of `last=<...>`.
WANT = {
    "light": "MAX88922 RGB Sensor",
    "proximity": "MAX88922 Proximity Sensor",
    "barometer": "LPS25H Barometer Sensor",
    "accelerometer": "MPU6500 Acceleration Sensor",
}
LAST_RE = re.compile(r"last=<([^>]*)>")


def adb_shell(cmd):
    res = subprocess.run(
        ["adb", "-s", SERIAL, "shell", cmd],
        capture_output=True, text=True, timeout=ADB_TIMEOUT_S,
    )
    if res.returncode != 0:
        raise RuntimeError(f"adb rc={res.returncode}: {res.stderr.strip()[:200]}")
    return res.stdout


def parse_sensors(dump, uptime_now):
    """Return {name: row}. uptime_now is the device uptime read after the dump."""
    # Header lines carry last=<values..., ts_ns>; indented lines carry the status.
    headers = [l for l in dump.splitlines() if "|" in l and "last=" in l]
    status_lines = [l for l in dump.splitlines() if l.startswith((" ", "\t")) and "status:" in l]
    out = {}
    for name, label in WANT.items():
        header = next((h for h in headers if label in h), None)
        if header is None:
            out[name] = {"status": "unknown", "reason": "sensor not in dump"}
            continue
        m = LAST_RE.search(header)
        try:
            parts = [p.strip() for p in m.group(1).split(",")]
            ts_ns = int(parts[-1])
            vals = [float(p) for p in parts[:-1]]
        except (AttributeError, ValueError):
            out[name] = {"status": "unknown", "reason": "unparseable last="}
            continue
        active = any(label in l and "status: active" in l for l in status_lines)
        if ts_ns == 0:
            out[name] = {"status": "unknown", "reason": "no event yet", "active": active}
            continue
        age = uptime_now - ts_ns / 1e9
        row = {"active": active, "age_s": round(age, 2), "values": vals}
        if not active:
            row.update(status="unknown", reason="not active (no listener)")
        elif age > MAX_AGE_S:
            row.update(status="unknown", reason=f"stale event age {age:.0f}s")
        elif age < -SKEW_S:
            row.update(status="unknown", reason=f"event {-age:.1f}s in future: clock mismatch")
        else:
            row["status"] = "ok"
        out[name] = row
    return out


def parse_battery(text):
    def grab(key):
        m = re.search(rf"^\s*{key}:\s*(\S+)", text, re.M)
        return m.group(1) if m else None
    level = grab("level")
    return {
        "level_pct": int(level) if level and level.isdigit() else None,
        "usb_powered": grab("USB powered") == "true",
        "ac_powered": grab("AC powered") == "true",
        "status_code": int(grab("status")) if (grab("status") or "").isdigit() else None,
    }


def parse_wifi(text):
    """Link RSSI, frequency and speed from the mWifiInfo line; SSID and BSSID are not kept.
    A missing or disconnected link gives status unknown with a reason, never a number."""
    line = text.strip()
    if not line:
        return {"status": "unknown", "reason": "no mWifiInfo line"}
    m = re.search(r"RSSI: (-?\d+)", line)
    state = re.search(r"Supplicant state: (\w+)", line)
    if not m or (state and state.group(1) != "COMPLETED") or int(m.group(1)) <= -127:
        return {"status": "unknown", "reason": "wifi not connected"
                + (f" ({state.group(1)})" if state else "")}
    f = re.search(r"Frequency: (\d+)MHz", line)
    sp = re.search(r"Link speed: (\d+)Mbps", line)
    return {"status": "ok", "rssi_dbm": int(m.group(1)),
            "frequency_mhz": int(f.group(1)) if f else None,
            "link_speed_mbps": int(sp.group(1)) if sp else None}


def usb_presence_note():
    """Explain an adb failure from the host USB bus, so a reader can tell a
    detached phone from one attached in MTP mode with USB debugging off.
    Returns '' when lsusb is unavailable or fails (no claim made)."""
    try:
        res = subprocess.run(["lsusb"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return ""
    if res.returncode != 0:
        return ""
    ids = re.findall(r"ID ([0-9a-fA-F]{4}):([0-9a-fA-F]{4})", res.stdout)
    samsung = [(v, p) for v, p in ids if v.lower() == "04e8"]
    if not samsung:
        return "phone not present on host USB"
    if any(p.lower() == "6860" for _, p in samsung):
        return ("phone attached on USB in MTP mode only (04e8:6860), no ADB interface; "
                "enable USB debugging on the phone")
    return (f"phone attached on USB (04e8:{samsung[0][1]}), adb does not enumerate it; "
            "enable USB debugging on the phone")


def sample():
    wall = time.time()
    try:
        out = adb_shell(
            "dumpsys sensorservice; echo __BATTERY__; dumpsys battery; "
            "echo __UPTIME__; cat /proc/uptime; "
            "echo __WIFI__; dumpsys wifi | grep -m1 mWifiInfo"
        )
    except Exception as e:  # adb failure -> explicit UNKNOWN row
        note = usb_presence_note()
        reason = f"adb: {e}" + (f" [{note}]" if note else "")
        return {"wall_ts": round(wall, 3), "status": "unknown", "reason": reason}
    try:
        sensors_part, rest = out.split("__BATTERY__", 1)
        battery_part, uptime_part = rest.split("__UPTIME__", 1)
        uptime_part, _, wifi_part = uptime_part.partition("__WIFI__")
        uptime_now = float(uptime_part.split()[0])
    except (ValueError, IndexError):
        return {"wall_ts": round(wall, 3), "status": "unknown", "reason": "unparseable adb output"}
    return {
        "wall_ts": round(wall, 3),
        "device_uptime_s": uptime_now,
        "sensors": parse_sensors(sensors_part, uptime_now),
        "battery": parse_battery(battery_part),
        "wifi": parse_wifi(wifi_part),
        "source": "adb dumpsys sensorservice + battery + wifi link (read-only)",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--interval", type=float, default=60.0)
    ap.add_argument("--out", default="note3_samples.jsonl")
    args = ap.parse_args()
    for i in range(args.count):
        row = sample()
        with open(args.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
        print(json.dumps(row, sort_keys=True), flush=True)
        if i + 1 < args.count:
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())

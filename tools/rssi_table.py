#!/usr/bin/env python3
"""Rolling RSSI table, one row per vantage, with age. Derived numbers only.

Usage: python3 -I tools/rssi_table.py --site SITE

Vantages:
  redmi10         the Redmi10 body-app observation queue (needs its own
                  bounded tail read and phone-clock lag correction)
  router-station  the router feed's own view of the Redmi-10 client
  note3           the Note3 adb sampler's own Wi-Fi link RSSI (host wall_ts,
                  one row per minute). This is the sampler path, NOT the
                  Note3 body-app perception stream (silent since 2026-10-14;
                  the `household-phones` duty names it). Stale bound is
                  NOTE3_STALE_S, wider than the sampler's 300 s row gate in
                  tools/household_collector.py only in that a 2-minute poll
                  may legitimately see a row up to ~2 intervals old.

Output: SITE/senses/map/rssi-table.json and one appended row per run in
SITE/senses/map/rssi-history.jsonl (site-local, gitignored).

Rules:
  - A vantage with no readable log, no row inside the tail, or a row older
    than its own bound is UNKNOWN. Absence is never reported as a number.
  - "unavailable" RSSI rows are reported as UNAVAILABLE with their reason;
    they do not fall back to an older number.
  - BLE: only the newest ble_scan_state is read. sightings is a count of
    advertisements in the last window; no device addresses or names are
    read or stored here.
  - Host iw/BLE scans are NOT part of this slice (iw is not on PATH; a host
    BLE scan of neighbours' devices is a new collection and is not started).
"""
import datetime
import glob as _glob
import importlib.util
import json
import os
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("rssi_text", Path(__file__).with_name("rssi_text.py"))
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)

HERE = ""           # SITE/senses/map, set by configure()
SITE = ""            # site root, set by configure()
OUT = ""             # HERE/rssi-table.json, set by configure()
REDMI10_LOG = os.environ.get(
    "MISHE_REDMI10_OBSERVATIONS",
    "/home/mesh-home/android-body/.mishe-tauftauf/body/queues/redmi10.observations.log",
)
ROUTER_LOG = ""      # SITE/network/router.jsonl, set by configure()
NOTE3_GLOB = ""      # SITE/spatial/work/household/note3_samples_run*.jsonl
# The router producer writes on a 5-minute timer, so its own freshness bound is
# wider. Measured over the two-day log it keeps (511 rows to 2026-12-22): row
# gaps median 338 s, p99 375 s, and 61% of gaps exceed 330 s -- a 330 s bound
# read a healthy feed as stale most of the time (08:53Z live: 333.8 s old,
# UNKNOWN). 450 s is one missed poll beyond the p99 gap; a real outage (the
# 713 s max gap, or a failed poll) still reads UNKNOWN.
ROUTER_STALE_S = 450
# The Note3 sampler writes one row per minute; a 2-minute poll sees rows up
# to ~2 intervals old. 180 s (three samples) is the vantage bound.
NOTE3_STALE_S = 180
# Station to read from the router feed; matched by DHCP name, not by hashed id.
ROUTER_DEVICE = os.environ.get("MISHE_ROUTER_DEVICE_NAME", "Redmi-10")
TAIL_BYTES = 256 * 1024
STALE_S = 60
NOW = datetime.datetime.now(datetime.timezone.utc)


def configure(site, now=None):
    """Point the table at one site; the site is an argument, never the file location."""
    global HERE, SITE, OUT, ROUTER_LOG, NOTE3_GLOB, NOW
    SITE = os.path.abspath(site)
    HERE = os.path.join(SITE, "senses", "map")
    OUT = os.path.join(HERE, "rssi-table.json")
    ROUTER_LOG = os.path.join(SITE, "network", "router.jsonl")
    NOTE3_GLOB = os.path.join(SITE, "spatial", "work", "household", "note3_samples_run*.jsonl")
    if now is not None:
        NOW = now


def _age_text(age_s):
    """Age in the bands the map uses (tools/map_tiles.py ``_age_text``): seconds
    under two minutes, minutes under two hours, hours under 48 h, days beyond.
    Raw seconds for a multi-hour stall (live 03:49Z: ``10936.4 s old`` beside the
    phone line's ``3 h``) are unreadable on the pane; the numeric ``*_age_s`` fields
    stay raw for consumers that need the number."""
    if age_s < 120:
        return "%d s" % age_s
    if age_s < 7200:
        return "%d min" % (age_s // 60)
    if age_s < 48 * 3600:
        return "%d h" % (age_s // 3600)
    return "%.1fd" % (age_s / 86400)


def tail_lines(path):
    return rt.tail_lines(path, TAIL_BYTES)


def age_of(epoch):
    return round(NOW.timestamp() - epoch, 1)




MAX_PHONE_LAG_S = 600  # a phone stamp lag beyond this is not a clock offset; call it unreadable


def phone_stamp_lag(path, lines):
    """Host write time of the log minus the newest phone row stamp, in seconds.

    The phone stamps rows with its own clock, which runs behind the host (measured
    2026-11-28: a steady ~79 s, rows still arriving every 5 s). Freshness is judged
    on the stamp age minus this lag, so a constant offset is not a stale sample.
    Returns None when the lag cannot be read or is not plausible.
    """
    newest = None
    for line in lines:
        epoch = rt.row_epoch(line)
        if epoch is not None:
            newest = max(newest or 0, epoch)
    if newest is None:
        return None
    lag = os.path.getmtime(path) - newest
    if lag < 0 or lag > MAX_PHONE_LAG_S:
        return None
    return round(lag, 1)


def redmi10_vantage():
    base = {"vantage": "redmi10", "source": REDMI10_LOG}
    if not os.path.exists(REDMI10_LOG):
        return dict(base, rssi="UNKNOWN", reason="log missing")
    try:
        lines = tail_lines(REDMI10_LOG)
    except OSError as exc:
        return dict(base, rssi="UNKNOWN", reason=f"read failed: {exc.__class__.__name__}")
    lag = phone_stamp_lag(REDMI10_LOG, lines)
    base["phone_stamp_lag_s"] = lag
    last_rssi = None
    last_ble = None
    for line in reversed(lines):
        if last_rssi is None:
            parsed = rt.parse_rssi_line(line)
            if parsed is not None:
                last_rssi = parsed
        if last_ble is None:
            parsed_ble = rt.parse_ble_line(line)
            if parsed_ble is not None:
                last_ble = parsed_ble
        if last_rssi and last_ble:
            break
    out = dict(base)
    if last_rssi is None:
        out["rssi"] = "UNKNOWN"
        out["reason"] = "no wifi_link_rssi row in tail"
    else:
        kind, value, epoch = last_rssi
        age = age_of(epoch)
        out["rssi_age_s"] = age
        if lag is None:
            out["rssi"] = "UNKNOWN"
            out["reason"] = "phone clock lag unreadable; freshness not judged"
        elif age - lag > STALE_S:
            out["rssi"] = "UNKNOWN"
            out["reason"] = (f"newest RSSI row is {_age_text(round(age - lag, 1))} old after the "
                             f"{lag} s phone clock lag (stale > {STALE_S} s)")
        elif kind == "value":
            out["rssi"] = value
            out["rssi_dbm"] = value
        else:
            out["rssi"] = "UNAVAILABLE"
            out["reason"] = f"phone reports {value}"
    if last_ble is None:
        out["ble"] = "UNKNOWN"
    else:
        epoch, body = last_ble
        fields = rt.parse_kv_fields(body)
        out["ble_age_s"] = age_of(epoch)
        out["ble"] = {
            "adapter": fields.get("adapter"),
            "phase": fields.get("phase"),
            "sightings": fields.get("sightings"),
            "last_error": fields.get("last_error"),
        }
        if lag is None or out["ble_age_s"] - lag > STALE_S:
            out["ble"] = "UNKNOWN (stale)"
    return out


def router_vantage():
    """Router's own view of one station (read-only feed from network/router.jsonl).

    The feed is one JSON object per line, written every 5 min. Its own ts is
    checked against ROUTER_STALE_S; a missing client, WAN down or a failed
    poll is UNKNOWN, never a number.
    """
    base = {"vantage": "router-station", "source": ROUTER_LOG, "device": ROUTER_DEVICE}
    if not os.path.exists(ROUTER_LOG):
        return dict(base, rssi="UNKNOWN", reason="router feed missing")
    try:
        lines = rt.nonblank_lines(tail_lines(ROUTER_LOG))
    except OSError as exc:
        return dict(base, rssi="UNKNOWN", reason=f"read failed: {exc.__class__.__name__}")
    if not lines:
        return dict(base, rssi="UNKNOWN", reason="router feed empty")
    try:
        rec = rt.parse_json_line(lines[-1])
    except ValueError:
        return dict(base, rssi="UNKNOWN", reason="newest router row is not JSON")
    if not rec.get("ok") or not isinstance(rec.get("ts"), (int, float)):
        return dict(base, rssi="UNKNOWN", reason="router poll not ok or no ts")
    age = age_of(rec["ts"])
    out = dict(base, rssi_age_s=age, wan_up=(rec.get("wan") or {}).get("up"))
    if age > ROUTER_STALE_S:
        out["rssi"] = "UNKNOWN"
        out["reason"] = f"router row is {_age_text(age)} old (stale > {ROUTER_STALE_S} s)"
        return out
    matches = [c for c in rec.get("clients", []) if c.get("name") == ROUTER_DEVICE]
    if not matches:
        out["rssi"] = "UNKNOWN"
        out["reason"] = "device not in router client list"
        return out
    if len(matches) > 1:
        out["rssi"] = "UNKNOWN"
        out["reason"] = "device name matches more than one client"
        return out
    c = matches[0]
    if not isinstance(c.get("dbm"), (int, float)):
        out["rssi"] = "UNKNOWN"
        out["reason"] = "client row has no dbm"
        return out
    out["rssi"] = int(c["dbm"])
    out["rssi_dbm"] = int(c["dbm"])
    out["band_ghz"] = c.get("band")
    out["client_id"] = c.get("id")
    return out


def note3_vantage():
    """Note3's own Wi-Fi link RSSI from the adb sampler (read-only, bounded tail).

    The sampler writes one derived JSON row per minute to
    spatial/work/household/note3_samples_run*.jsonl with a host `wall_ts`
    and `wifi: {status, rssi_dbm}`. This reader takes the newest row across
    those files by `wall_ts`, requires `wifi.status == "ok"` with a numeric
    `rssi_dbm`, and judges it against NOTE3_STALE_S. A disconnected or
    unknown wifi row is UNKNOWN naming the sampler's reason; an older ok
    value is never substituted. This is the sampler path only: the Note3
    body-app stream (silent since 2026-10-14) is a different path, reported
    by the `household-phones` duty, and must not be answered for here.
    """

    base = {"vantage": "note3", "source": NOTE3_GLOB}
    paths = sorted(_glob.glob(NOTE3_GLOB))
    if not paths:
        return dict(base, rssi="UNKNOWN", reason="no Note3 sampler file")
    best = None
    for path in paths:
        try:
            lines = tail_lines(path)
        except OSError:
            continue
        for line in reversed(rt.nonblank_lines(lines)):
            rec = rt.parse_note3_row(line)
            if rec is None:
                continue
            ts = rec.get("wall_ts")
            if not isinstance(ts, (int, float)):
                continue
            if best is None or ts > best[0]:
                best = (ts, rec, path)
            break
    if best is None:
        return dict(base, rssi="UNKNOWN", reason="no readable Note3 sampler row in tail")
    ts, rec, path = best
    out = dict(base, source=path)
    age = age_of(ts)
    out["rssi_age_s"] = age
    wifi = rec.get("wifi") or {}
    if wifi.get("status") != "ok" or not isinstance(wifi.get("rssi_dbm"), (int, float)):
        out["rssi"] = "UNKNOWN"
        # Name the row's own diagnostic (e.g. adb device not found) before the
        # per-channel reason, so a reader sees why the sampler has no RSSI.
        out["reason"] = ("Note3 sampler %s" % (rec.get("reason")
               or wifi.get("reason") or wifi.get("status") or "no value"))
        return out
    if age > NOTE3_STALE_S:
        out["rssi"] = "UNKNOWN"
        out["reason"] = f"Note3 sampler row is {_age_text(age)} old (stale > {NOTE3_STALE_S} s)"
        return out
    out["rssi"] = int(wifi["rssi_dbm"])
    out["rssi_dbm"] = int(wifi["rssi_dbm"])
    out["frequency_mhz"] = wifi.get("frequency_mhz")
    return out

def main(argv=None):
    # `--site` is required by the duty; the env fallback covers a bare
    # invocation from a unit rendered before the duty carried it (the
    # pinned-release unit passes no --site until the pin moves).
    if argv is None:
        argv = sys.argv[1:]
    if "--site" not in argv:
        site = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
        if not site:
            raise SystemExit("no site home: pass --site or set MISHE_SEED_HOME")
        argv = list(argv) + ["--site", site]
    args = rt.parse_cli(argv, "Rolling RSSI table for one site.")
    configure(args.site)
    table = {
        "generated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stale_after_s": STALE_S,
        "vantages": [redmi10_vantage(), router_vantage(), note3_vantage()],
        "not_yet": ["host iw/BLE (iw missing; BLE scan of neighbours not started)"],
    }
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(table, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, OUT)
    # One compact row per run, appended, so timed matches against labelled moments are possible.
    # Numbers and counts only: no BLE addresses or names.
    row = {"at": table["generated_at"], "vantages": []}
    for v in table["vantages"]:
        ble = v.get("ble")
        row["vantages"].append({
            "vantage": v["vantage"],
            "rssi": v.get("rssi"),
            "rssi_age_s": v.get("rssi_age_s"),
            "reason": v.get("reason"),
            "ble_sightings": ble.get("sightings") if isinstance(ble, dict) else ble,
        })
    with open(os.path.join(HERE, "rssi-history.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    json.dump(table, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()

"""Boundary for the network window: decodes probe rows, timestamps and the router's read-only output.

All text interpretation for tools/network_view.py lives here; the view acts on decoded values.
The speed reading's own log is decoded here too, so tools/network_speed.py reads decoded
values and never parses text itself.
"""
import json
import math
import os
import re
import select
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PAUSE_POOL_MAX = 8  # the journal (a subprocess doing file I/O) bounds pause-lookup concurrency, not the run count; see device_outage_phrase

# Unreadable lines the decoders below dropped. Each decoder call resets them and counts its own
# skips, so a caller reading one log can say a reading is missing instead of drawing the rest as
# if the log were whole.
#
# A line can also start with a run of NUL bytes and carry a complete, valid row behind them: a row
# allocated at shutdown whose bytes never reached disk, overwritten in place by the next append
# (probe.jsonl, 2026-12-11T10:54:03Z and 2026-12-15T06:16:32Z). Those rows are kept, not dropped:
# the reading is there. `NUL_HOLES` counts those lines. A NUL hole with no row behind it, and any
# other line that yields no row, is counted in `SKIPPED_LINES`: its reading is gone.
SKIPPED_LINES = [0]
NUL_HOLES = [0]


def _decode_line(line):
    """The row on one log line, or None when the line holds no readable row.

    A NUL run in front of the row is counted in `NUL_HOLES` and stripped; the rest of the line is
    decoded as usual. A line with neither a row nor zeros counts as a lost row.
    """
    body = line
    if body.startswith("\x00"):
        NUL_HOLES[0] += 1
        body = body.lstrip("\x00")
    if not body.strip():
        return None
    try:
        row = json.loads(body)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _reset_counts():
    SKIPPED_LINES[0] = 0
    NUL_HOLES[0] = 0


def _decode_lines(lines):
    """Rows of `lines`; every line that yields no row is counted in `SKIPPED_LINES`."""
    out = []
    _reset_counts()
    for line in lines:
        if not line.strip():
            continue
        row = _decode_line(line)
        if row is None:
            SKIPPED_LINES[0] += 1
            continue
        out.append(row)
    return out


def decode_rows(text, limit=1440):
    """Decoded rows of the newest `limit` lines, oldest first; an unreadable line is skipped.

    The counts are left in `SKIPPED_LINES` and `NUL_HOLES` for the caller.
    """
    return _decode_lines(text.splitlines()[-limit:])


def decode_json_lines(text, limit=None):
    """Decoded rows of a JSON-lines log, oldest first. Malformed lines are skipped and counted.

    Same shape as :func:`decode_rows` without the age filter, for the speed and device logs.
    The counts are left in `SKIPPED_LINES` and `NUL_HOLES` for the caller.
    """
    lines = text.splitlines()
    return _decode_lines(lines if limit is None else lines[-limit:])


def doc_summary(doc):
    """First line of a module docstring, used as the argparse description."""
    return doc.splitlines()[0]


def decode_git_version(stdout):
    """(short sha, commit time) from `git log --format='%h %ct'` output; ValueError when malformed."""
    sha, ct = stdout.split()
    return sha, int(ct)


def parse_argv(parser, argv):
    """The parsed command-line arguments for a parser built by the caller."""
    return parser.parse_args(argv)


def row_age_seconds(row):
    try:
        t = time.mktime(time.strptime(row["at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    except (KeyError, ValueError, TypeError):
        return None
    return time.time() - t


NEIGHBOUR_STATES = frozenset({"REACHABLE", "STALE", "DELAY", "PROBE", "FAILED", "INCOMPLETE", "NOARP", "PERMANENT"})


def decode_neighbour(stdout):
    """The kernel's state word from `ip -4 neigh show <addr>` output; UNKNOWN when unreadable."""
    fields = stdout.split()
    state = fields[-1] if fields else ""
    return state if state in NEIGHBOUR_STATES else "UNKNOWN"


def decode_router(stdout):
    """(uptime_days, load, wan_up) from the three read-only lines; ValueError when malformed."""
    lines = stdout.splitlines()
    if len(lines) < 3:
        raise ValueError("short router output")
    return float(lines[0]) / 86400, lines[1], '"up":true' in lines[2]


def band_name(freq):
    """'2.472' (the channel frequency in GHz the router reports) -> '2.4'; '5.200' -> '5'."""
    try:
        ghz = float(freq)
    except ValueError:
        return freq
    if 2.4 <= ghz < 2.5:
        return "2.4"
    if 4.9 <= ghz < 5.9:
        return "5"
    if 5.9 <= ghz < 7.2:
        return "6"
    return freq


def decode_wifi_ids(stdout, client_id):
    """Client ids and signal strengths per band from the router's read-only Wi-Fi listing.

    Input: one "BAND <ghz>" line per radio, then one line per associated client
    ("<MAC> <dBm> dBm ..."). Returns {band: [(id, dBm), ...]}. Each MAC is mapped through
    `client_id`, the same short non-reversible hash the router row stores, so a caller can
    look the device's name up in a recorded row without holding an address. ValueError when
    no radio was listed.
    """
    bands, band = {}, None
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "BAND":
            band = band_name(parts[1])
            bands.setdefault(band, [])
        elif band is not None and len(parts) >= 3 and parts[2] == "dBm":
            try:
                bands[band].append((client_id(parts[0]), int(parts[1])))
            except (ValueError, TypeError):
                continue
    if not bands:
        raise ValueError("no radio in router output")
    return bands


def decode_wifi(stdout):
    """Client signal strengths per band from the router's read-only Wi-Fi listing.

    Counts and dBm only, keyed by band; the ids decode_wifi_ids would build are dropped here, so
    no device identity leaves this function. ValueError when no radio was listed.
    """
    return {band: [dbm for _id, dbm in clients]
            for band, clients in decode_wifi_ids(stdout, lambda mac: mac).items()}


def decode_wifi_radio(lines):
    """Channel, frequency, channel width and noise floor from one radio's read-only ``iwinfo ... info`` lines.

    Missing or unknown fields stay None (UNKNOWN in the window); no SSID, MAC or signal is kept.
    ``width_mhz`` comes from the same Channel line's ``HT Mode: HE80`` (or HT/VHT) field; a driver
    that prints no mode leaves it None, never a guessed 20 MHz.
    """
    info = {"channel": None, "freq_ghz": None, "noise_dbm": None, "width_mhz": None}
    for line in lines:
        m = CHANNEL_LINE.search(line)
        if m:
            info["channel"] = int(m.group(1))
            info["freq_ghz"] = float(m.group(2))
        m = HT_MODE_LINE.search(line)
        if m:
            info["width_mhz"] = int(m.group(1))
        m = NOISE_LINE.search(line)
        if m:
            info["noise_dbm"] = int(m.group(1))
    return info if any(v is not None for v in info.values()) else None


_EPOCH_CACHE = {}
_EPOCH_CACHE_MAX = 4 * 65536


def utc_epoch(stamp):
    """'2026-11-10T09:49:30Z' or '2026-11-10T09:49Z' -> epoch seconds.

    Cached: the log and probe readers call this once per stored line and the same
    second repeats across lines, so a full sing-box log (155k lines, 85k distinct
    stamps) turned one window draw into ~1.5 s of strptime. A stamp is a fixed
    point in time, so a hit is exact; the cache is bounded and cleared whole.
    """
    hit = _EPOCH_CACHE.get(stamp)
    if hit is not None:
        return hit
    import calendar
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ"):
        try:
            out = calendar.timegm(time.strptime(stamp, fmt))
            if len(_EPOCH_CACHE) >= _EPOCH_CACHE_MAX:
                _EPOCH_CACHE.clear()
            _EPOCH_CACHE[stamp] = out
            return out
        except (TypeError, ValueError):
            continue
    raise ValueError(f"unreadable UTC stamp: {stamp!r}")


def since_clock(epoch, now):
    """`HH:MMZ` today (UTC), else `MM-DD HH:MMZ`: a silence begun yesterday must not read as today's."""
    start = time.gmtime(epoch)
    if time.strftime("%Y-%m-%d", time.gmtime(now)) == time.strftime("%Y-%m-%d", start):
        return time.strftime("%H:%MZ", start)
    return time.strftime("%m-%d %H:%MZ", start)


def is_down(verdict_text):
    return verdict_text.startswith("DOWN")


# Router self-limit: above this 5-minute load, or below this much free RAM, the router is busy and the
# probe holds off (see network_router.backoff_reason) and the window marks it over the limit. The gate
# reads the 5-minute average, not the 1-minute one: a single 1-minute burst (the router sits near 0.1
# and spikes to 1 or 2 for a sample) held the probe off for a whole cooldown and blinded the duty.
LOAD_LIMIT = 1.0
MEM_FLOOR_MB = 120.0


def router_over_limit(rl):
    """True when a router_load dict is over the self-limit, False when within it, None when unmeasured.

    The 5-minute average decides; a row that predates load_5m falls back to the 1-minute value.
    """
    if not isinstance(rl, dict):
        return None
    load = rl.get("load_5m")
    if load is None:
        load = rl.get("load_1m")
    mem = rl.get("mem_available_mb")
    if load is None or mem is None:
        return None
    return load > LOAD_LIMIT or mem < MEM_FLOOR_MB


# A breach is judged from the last six hours of reads. A longer gap than LOAD_RUN_GAP_S between load
# samples ends the run, because a throttled producer writes skip rows without numbers and two
# breaches hours apart are not one sustained breach. LOAD_ALARM_SPAN_S is how long a run must last
# before the network-router-load duty turns RED; the window prints the same span against it.
LOAD_RUN_WINDOW_S = 6 * 3600
LOAD_RUN_GAP_S = 1200
LOAD_ALARM_SPAN_S = 1800
LOAD_RUN_FUTURE_S = 5       # a row may be a few seconds ahead of the caller's clock


def load_run(rows, now):
    """The newest router load sample in the window, and how long its over-limit run has lasted.

    Returns {"ts", "ago_s", "over", "span_s", "load", "mem_mb"}, or None when no row of the last
    ``LOAD_RUN_WINDOW_S`` carries readable load/free-RAM numbers. Rows without numbers (throttled
    reads) are skipped rather than read as calm, and ``span_s`` is zero unless the newest sample
    is over the limit. One walk feeds both the duty and the window, so they cannot disagree about
    how long a breach has lasted.
    """
    samples = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        rl = row.get("router_load")
        over = router_over_limit(rl)
        if over is None:
            continue
        try:
            ts = float(row["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= now - ts <= LOAD_RUN_WINDOW_S and ts <= now + LOAD_RUN_FUTURE_S:
            samples.append((ts, over, rl))
    if not samples:
        return None
    samples.sort(key=lambda item: item[0])
    last_ts, last_over, last_rl = samples[-1]
    span = 0.0
    if last_over:
        start = prev = last_ts
        for ts, over, _ in reversed(samples[:-1]):
            if not over or prev - ts > LOAD_RUN_GAP_S:
                break
            start = prev = ts
        span = last_ts - start
    load = last_rl.get("load_5m")
    if load is None:
        load = last_rl.get("load_1m")
    return {"ts": last_ts, "ago_s": now - last_ts, "over": last_over, "span_s": span,
            "load": load, "mem_mb": last_rl.get("mem_available_mb")}


STATION_LINE = re.compile(r"^([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})\s+(-?\d+)\s+dBm")
RATE_LINE = re.compile(r"^\s*(RX|TX):\s*([\d.]+)\s*MBit/s")
CHANNEL_LINE = re.compile(r"Channel:\s*(\d+)\s*\(([\d.]+)\s*GHz\)")
HT_MODE_LINE = re.compile(r"HT Mode:\s*(?:HT|VHT|HE)(\d+)")
NOISE_LINE = re.compile(r"Noise:\s*(-?\d+)\s*dBm")
RADIO_STAT_LINES = {
    "tx_ok": re.compile(r"^\s*Tx success\s*=\s*(\d+)"),
    "tx_fail": re.compile(r"^\s*Tx fail count\s*=\s*(\d+)"),
    "rx_ok": re.compile(r"^\s*Rx success\s*=\s*(\d+)"),
    "rx_crc": re.compile(r"^\s*Rx with CRC\s*=\s*(\d+)"),
    "temp_c": re.compile(r"^\s*CurrentTemperature\s*=\s*(-?\d+)"),
}
# The driver prints its own polling-error rate after the same fail counter: "Tx fail count = 11221647, PER=3.3%".
# It counts lost frames, not failed attempts, so it is kept apart from the counter arithmetic.
RADIO_PERCENT_LINES = {
    "tx_per": re.compile(r"^\s*Tx fail count\s*=\s*\d+,\s*PER=([\d.]+)%"),
}
# The home router has one access point per band: ra0 on 2.4 GHz, rax0 on 5 GHz. The probe's remote read
# asks for exactly these, and a good row carries both; a row that carries only one band means that radio
# (or its iwinfo/iwpriv pass) went silent, not that the house has one band. The probe builds its radio
# map and its remote loop from this, so a request and an expectation cannot drift apart.
RADIO_BANDS = (("ra0", "2.4"), ("rax0", "5"))
EXPECTED_BANDS = tuple(band for _name, band in RADIO_BANDS)


def decode_radio_stats(lines):
    """Transmit/receive counters and temperature from one radio's read-only ``iwpriv ... stat`` lines.

    All counters are cumulative since the router booted, so they are useful only as a difference
    between two reads. A counter the driver did not print stays out of the dict (None in the
    window), and a radio that printed none of them yields None, never a clean radio. ``tx_per`` is
    the driver's own frame-error rate in percent, kept as a float; older reads do not carry it.
    """
    stats = {}
    for line in lines:
        for key, pattern in RADIO_STAT_LINES.items():
            m = pattern.match(line)
            if m:
                stats[key] = int(m.group(1))
        for key, pattern in RADIO_PERCENT_LINES.items():
            m = pattern.match(line)
            if m:
                stats[key] = float(m.group(1))
    return stats or None


def decode_router_output(stdout, bands, client_id):
    """Row body from the router's combined read-only output; ValueError when it is not what we asked for.

    ``bands`` maps radio name to GHz; ``client_id`` maps a MAC to its short hash. The MAC itself is
    never kept in the returned body.
    """
    sections = {}
    current = None
    uptime_line = None
    for line in stdout.splitlines():
        if line.startswith("UPTIME "):
            uptime_line = line.split(None, 1)[1]
            current = None
        elif line in ("LEASES", "WAN", "LOAD", "TOP", "LINKS", "VPN", "TCP", "PHY", "SURVEY") or line.startswith("RADIO "):
            current = line
            sections.setdefault(current, [])
        elif current is not None:
            sections[current].append(line)
    if uptime_line is None:
        raise ValueError("no uptime line from the router")
    uptime_s = float(uptime_line)

    names = {}
    # The DHCP lease table as (address, hostname, client id): the probe finds a device by its
    # hostname when its private MAC rotates. The MAC itself is hashed like the client ids.
    leases = []
    for line in sections.get("LEASES", []):
        parts = line.split()
        if len(parts) >= 4:
            host = parts[3] if parts[3] != "*" else ""
            names[parts[1].lower()] = host or "unnamed device"
            leases.append({"ip": parts[2], "host": host, "id": client_id(parts[1])})

    radios = []
    clients = []
    for radio, band in bands.items():
        key = "RADIO " + radio
        lines = sections.get(key, [])
        info = decode_wifi_radio(lines)
        if info is None:
            # iwinfo printed no channel or noise (or the remote read never reached this radio): keep the
            # band in the row with every field None, so a silent radio is evidence a reader can see, never
            # a band that quietly vanished from the read and left a calm one-band row behind.
            info = {"channel": None, "freq_ghz": None, "noise_dbm": None, "width_mhz": None}
        radios.append({"band": band, **info, "stats": decode_radio_stats(lines)})
        current_station = None
        for line in lines:
            m = STATION_LINE.match(line.strip())
            if m:
                mac = m.group(1)
                current_station = {"id": client_id(mac), "name": names.get(mac.lower(), "unnamed device"),
                                   "band": band, "dbm": int(m.group(2)), "rx": None, "tx": None}
                clients.append(current_station)
                continue
            r = RATE_LINE.match(line)
            if r and current_station is not None:
                current_station["rx" if r.group(1) == "RX" else "tx"] = float(r.group(2))

    wan = None
    wan_device = None
    wan_text = "\n".join(sections.get("WAN", [])).strip()
    if wan_text:
        try:
            status = json.loads(wan_text)
            wan = {"up": bool(status.get("up")), "uptime_s": int(status.get("uptime", 0))}
            wan_device = status.get("l3_device") or status.get("device") or None
        except (ValueError, TypeError, AttributeError):
            wan = None
    uplink = None
    if wan_device and isinstance(wan_device, str):
        uplink = decode_link_counters(sections.get("LINKS", []), wan_device)
    return {"uptime_s": round(uptime_s), "wan": wan, "uplink": uplink, "clients": clients,
            "leases": leases, "radios": radios,
            "router_load": decode_router_load(sections.get("LOAD", [])),
            "router_top": decode_router_top(sections.get("TOP", [])),
            "vpn": decode_router_vpn(sections.get("VPN", [])),
            "tcp": decode_router_tcp(sections.get("TCP", [])),
            "wan_link": decode_wan_link(sections.get("PHY", [])),
            "channel_crowd": decode_channel_crowd(
                sections.get("SURVEY", []),
                {radio.get("band"): radio.get("width_mhz") for radio in radios if isinstance(radio, dict)})}


def decode_router_tcp(lines):
    """TCP segments sent and retransmitted from the router's ``/proc/net/snmp`` read: {"out_segs",
    "retrans_segs"}, or None when absent.

    The probe sends the ``Tcp:`` header row and the value row as they are; columns are matched by
    header name, never by position, because the header's own ``Tcp:`` field is column 1 and a
    positional read silently shifts every counter by one. Both are the kernel's cumulative counters
    since the router booted; a missing or unparsable counter stays None, never zero, so an unread
    section cannot look like a lossless link.
    """
    rows = [line.split()[1:] for line in lines if line.split()[:1] == ["Tcp:"]]
    if len(rows) != 2 or len(rows[0]) != len(rows[1]):
        return None
    fields = dict(zip(rows[0], rows[1]))
    out, retrans = fields.get("OutSegs"), fields.get("RetransSegs")
    if out is None or retrans is None or not out.isdigit() or not retrans.isdigit():
        return None
    return {"out_segs": int(out), "retrans_segs": int(retrans)}


def decode_wan_link(lines):
    """Physical WAN link from the router's ``/sys/class/net/<device>`` reads, or None when absent.

    ``device`` is the default route's device. ``speed_mbps``, ``duplex``, ``carrier_up`` and
    ``carrier_down`` are the kernel's own values; ``rx_packets`` and ``rx_dropped`` are the same
    interface's cumulative counters (the scale a drop count needs). A field the kernel did not
    report stays None, never zero, so a driver without a speed file cannot look like a negotiated
    link and a missing counter cannot look like no drops.
    """
    fields = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and parts[0] != "WAN_STAT":
            fields[parts[0]] = parts[1]
        elif len(parts) == 3 and parts[0] == "WAN_STAT":
            fields[parts[1]] = parts[2]
    device = fields.get("device")
    if not device:
        return None

    def number(key):
        value = fields.get(key)
        return int(value) if value is not None and value.isdigit() else None

    return {"device": device, "speed_mbps": number("speed"), "duplex": fields.get("duplex"),
            "carrier_up": number("carrier_up_count"), "carrier_down": number("carrier_down_count"),
            "rx_packets": number("rx_packets"), "rx_dropped": number("rx_dropped")}


def overlap_channels(band, channel, width_mhz):
    """Channel numbers whose primary 20 MHz sits in our radio's occupied spectrum, or None if width unknown.

    The survey lists each neighbour's primary channel, not its bandwidth. On 5 GHz primaries are
    centred 20 MHz apart, so with a 40/80/160 MHz channel every primary of the same block shares
    spectrum with us (an 80 MHz radio on ch 48 also shares with APs whose primary is ch 36 or 44).
    On 2.4 GHz channels are centred 5 MHz apart, so a 20 MHz channel overlaps neighbours up to
    three channels away (ch 13 sees ch 10, 11 and 12 too). A missing width yields None, never a
    guess; a channel outside the standard 5 GHz blocks keeps only its own number.
    """
    if channel is None or width_mhz is None:
        return None
    if band == "2.4":
        reach = max(0, (width_mhz + 20) // 2 - 1) // 5
        return {c for c in range(1, 14) if abs(c - channel) <= reach}
    if width_mhz <= 20:
        return {channel}
    if 36 <= channel <= 64:
        base, span = 36, 8
    elif 100 <= channel <= 128:
        base, span = 100, 8
    elif 149 <= channel <= 161:
        base, span = 149, 4
    else:
        return {channel}
    if width_mhz >= 160 and base != 149:
        return set(range(base, base + 4 * span, 4))
    if width_mhz >= 80:
        if base == 149 or channel <= base + 12:
            return set(range(base, base + 16, 4))
        return set(range(base + 16, base + 32, 4))
    base80 = base if (base == 149 or channel <= base + 12) else base + 16
    first = base80 + ((channel - base80) // 4 // 2) * 8
    return {first, first + 4}


def decode_channel_crowd(lines, widths=None):
    """Other access points sharing each radio's channel and spectrum: {"<band>": {"channel", "others", "overlap"}}, or None.

    The router's own survey sees every AP around the house. ``others`` counts the survey's rows
    whose primary channel equals our channel; ``overlap`` counts those whose primary channel shares
    the radio's occupied spectrum (see overlap_channels), so an 80 MHz radio is not shown as if
    only same-channel APs mattered. Both include our own AP when the survey lists it, so they are
    "other networks" only as the survey sees them, not proof any one caused a garbled frame. A
    band whose survey yielded no rows keeps a channel (when iwinfo named one) and ``others`` None,
    and a band whose width the radio did not report keeps ``overlap`` None: unmeasured, never zero.
    """
    bands = dict(RADIO_BANDS)
    widths = widths or {}
    out = {}
    for line in lines:
        parts = line.split()
        if not parts or parts[0] not in bands:
            continue
        band = bands[parts[0]]
        channel = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        counts = {}
        for token in parts[2:]:
            ch_text, sep, n_text = token.partition(":")
            if sep and ch_text.isdigit() and n_text.isdigit():
                counts[int(ch_text)] = int(n_text)
        others = counts.get(channel) if channel is not None and counts else None
        overlap = None
        if others is not None:
            reach = overlap_channels(band, channel, widths.get(band))
            if reach is not None:
                overlap = sum(n for c, n in counts.items() if c in reach)
        out[band] = {"channel": channel, "others": others, "overlap": overlap}
    return out or None

def decode_router_vpn(lines):
    """Router VPN state: {"ps_ok", "sing_box", "tun0", "tun0_rx_bytes", "tun0_tx_bytes"}. Read-only;
    the process command line is never kept.

    ``ps_ok`` False means the process list could not be read, so ``sing_box`` is None (unknown, not
    "not running"). ``tun0`` is "up", "down" or "absent"; a missing section gives ``ps_ok`` False and
    ``tun0`` None, never a calm reading. The byte counters are the kernel's own, for judging whether
    the tunnel carries traffic; a counter that was not read is None, never zero, so a missing read
    cannot look like an idle tunnel.
    """
    if not lines:
        return {"ps_ok": False, "sing_box": None, "tun0": None,
                "tun0_rx_bytes": None, "tun0_tx_bytes": None}
    ps_ok = any(line.strip() == "PS_OK" for line in lines)
    sing_box = None
    if ps_ok:
        sing_box = any("sing-box" in line for line in lines)
    tun0 = "absent"
    counters = {}
    for line in lines:
        parts = line.split()
        if parts and parts[0] == "tun0":
            flags = parts[2].strip("<>").split(",") if len(parts) > 2 else []
            tun0 = "up" if "UP" in flags and parts[1] != "DOWN" else "down"
        elif len(parts) == 3 and parts[0] == "TUN0_STAT" and parts[2].isdigit():
            counters[parts[1]] = int(parts[2])
    return {"ps_ok": ps_ok, "sing_box": sing_box, "tun0": tun0,
            "tun0_rx_bytes": counters.get("rx_bytes"), "tun0_tx_bytes": counters.get("tx_bytes")}


def decode_router_top(lines):
    """The router's busiest process from one ``top -b -n1`` row: {"command", "cpu_pct"}, or None when absent.

    The top row reads ``PID PPID USER STAT VSZ %VSZ %CPU COMMAND``; a row that does not parse is None, never a
    guessed process name.
    """
    for line in lines:
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            cpu = float(parts[6].rstrip("%"))
        except ValueError:
            return None
        command = parts[7].split()[0].rsplit("/", 1)[-1] if parts[7].split() else None
        return {"command": command, "cpu_pct": cpu} if command else None
    return None


def decode_router_load(lines):
    """Router self-limit numbers from /proc/loadavg and MemAvailable: {"load_1m", "load_5m", "mem_available_mb"}.

    A missing or unreadable field is None, never zero, so a dead read cannot look like an idle router.
    """
    load_1m = None
    load_5m = None
    mem_mb = None
    for line in lines:
        parts = line.split()
        if load_1m is None and len(parts) >= 3 and parts[0].replace(".", "", 1).isdigit():
            load_1m = float(parts[0])
            if len(parts) >= 2 and parts[1].replace(".", "", 1).isdigit():
                load_5m = float(parts[1])
        elif len(parts) >= 2 and parts[0] == "MemAvailable:" and parts[1].isdigit():
            mem_mb = round(int(parts[1]) / 1024, 1)
    if load_1m is None and mem_mb is None:
        return None
    return {"load_1m": load_1m, "load_5m": load_5m, "mem_available_mb": mem_mb}


def decode_link_counters(lines, device):
    """RX/TX errors and drops of one interface from ``ip -s link show`` output, or None when absent.

    Cumulative since the router booted (kernel counters). An interface block is a header
    "N: name[@peer]: <flags>", then "RX:" and "TX:" column titles, each followed by one numbers line
    (RX: bytes packets errors dropped missed mcast; TX: bytes packets errors dropped carrier collsns).
    """
    counters = {}
    current = None
    for i, line in enumerate(lines):
        head = line.split()
        if line[:1].isdigit() and len(head) >= 2 and head[1].endswith(":"):
            current = head[1].rstrip(":").split("@")[0]
            continue
        tag = line.strip()[:3]
        if current != device or tag not in ("RX:", "TX:") or i + 1 >= len(lines):
            continue
        nums = lines[i + 1].split()
        if len(nums) >= 4 and all(n.isdigit() for n in nums[:4]):
            side = tag[:2].lower()
            counters[f"{side}_errors"] = int(nums[2])
            counters[f"{side}_dropped"] = int(nums[3])
    if len(counters) != 4:
        return None
    return {"device": device, **counters}


def counter_steps(values):
    """(total, restarted): what a cumulative counter went *up by* across these readings, and whether it
    ever went backwards.

    A kernel counter restarts at a router reboot or a driver reset.  Comparing only the endpoints
    misses a restart that sits inside the window: 1, 5, 2, 4 reads as 3 instead of 8.  A step
    backwards is therefore a restart: the value seen since it counts, and ``restarted`` says the
    total is a lower bound (whatever happened between the last read before the restart and the
    restart itself was never observed)."""
    total = 0
    restarted = False
    prev = None
    for value in values:
        if prev is not None:
            if value >= prev:
                total += value - prev
            else:
                total += value
                restarted = True
        prev = value
    return total, restarted


def decode_router_rows(text):
    """Router log rows that carry a numeric ``ts``, oldest first. Malformed lines are skipped."""
    return [row for row in decode_json_lines(text) if isinstance(row.get("ts"), (int, float))]


DEVICE_PING_MAX_AGE_S = 15 * 60
DEVICE_GAP_S = 900  # device pings run about every 3.5 min; a silence this long is unmeasured, not silent

# An hour counts as "awake" for the sleep-pattern note only when nearly every reading in it
# answered, and "asleep" only when nearly none did: a lossy hour (the 2.4 GHz band drops echoes)
# must not be folded into either side of the pattern.
SLEEP_HOUR_AWAKE = 0.9
SLEEP_HOUR_ASLEEP = 0.1
SLEEP_BAND_MIN_ROWS = 8  # fewer readings in a band than this: no honest verdict for that band


def read_device_ping_rows(path):
    """Expose an unreadable final row even when the log contains older usable samples."""
    text = path.read_text(encoding="utf-8").rstrip()
    if not text:
        return []
    history, _, last = text.rpartition("\n")
    newest = decode_json_lines(last)
    if not newest:
        raise ValueError("newest per-device ping row is unreadable")
    return decode_json_lines(history) + newest


def _nonnegative_number(value):
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def device_ping_sample(rows, now):
    """Return (devices, age in seconds, problem) for the newest timestamped sample."""
    if not rows:
        return None, None, "no per-device ping reading yet"
    last = rows[-1]
    if not isinstance(last, dict) or not _nonnegative_number(last.get("ts")):
        return None, None, "newest per-device ping timestamp is unreadable"
    timed = [row for row in rows if isinstance(row, dict) and _nonnegative_number(row.get("ts"))]
    newest = max(timed, key=lambda row: row["ts"])
    age = now - newest["ts"]
    if age > DEVICE_PING_MAX_AGE_S:
        return None, age, f"newest per-device ping reading is {age / 60:.0f} min old (STALE)"
    if age < -5:
        return None, age, "per-device ping reading is from the future"
    devices = newest.get("devices")
    if not isinstance(devices, dict) or not devices:
        return None, age, "newest per-device ping row has no device results"
    return devices, max(age, 0), None


def device_last_on_wifi(rows, name, now):
    """Timestamp of the last sample where the device was present on Wi-Fi, else None.

    "Not listed by the router" (wifi ABSENT) means the device left the Wi-Fi; the
    absence duration a reader cares about is since it was last seen on Wi-Fi, not
    since the newest contiguous failed-ping run started after a log gap. A device
    that was never seen on Wi-Fi in the retained rows returns None.
    """
    last = None
    for row in rows:
        if not isinstance(row, dict) or not _nonnegative_number(row.get("ts")):
            continue
        ts = row["ts"]
        if ts > now:
            continue
        result = (row.get("devices") or {}).get(name) if isinstance(row.get("devices"), dict) else None
        if not isinstance(result, dict):
            continue
        if result.get("wifi") != "ABSENT":
            last = ts
    return last


def device_open_silence_start(rows, name, now):
    """Start ts of the still-open failed run for one device, else None.

    Same run and gap rules as device_outage_phrase: a run is consecutive failed
    samples, a gap of more than DEVICE_GAP_S between samples ends it unmeasured,
    and a run whose last failed sample is older than DEVICE_GAP_S is no longer
    known to be open. The window names this duration in the head clause, because
    the pane cuts the history clause that says "still running since …" first.
    """
    start = end = None
    prev = None
    for row in rows:
        if not isinstance(row, dict) or not _nonnegative_number(row.get("ts")):
            continue
        ts = row["ts"]
        if ts > now:
            continue
        if prev is not None and ts - prev > DEVICE_GAP_S and start is not None:
            start = None
        prev = ts
        result = (row.get("devices") or {}).get(name) if isinstance(row.get("devices"), dict) else None
        if not isinstance(result, dict):
            continue
        if not device_ping_answered(result):
            if start is None:
                start = ts
            end = ts
        else:
            start = None
    if start is None or end is None or end < now - DEVICE_GAP_S:
        return None
    return start

SLEEP_LOOKBACK_DAYS = 7  # "usual" hours come from complete UTC days before today, not the rolling 24 h

def _sleep_band(rows, name, lo, hi):
    """(band_start, band_len) of awake hours in [lo, hi), or None; also whether there were enough rows.

    An hour counts toward the awake band only when at least SLEEP_HOUR_AWAKE of its readings
    answered, and toward the asleep band only when at most SLEEP_HOUR_ASLEEP did, so the lossy
    2.4 GHz band cannot fake either pattern. The longest contiguous band of awake hours is
    returned, wrapping past midnight (23Z joins 00Z); the hours just outside it are the wake and
    sleep transitions and are not judged as rest hours. Two clearly-off hours at least are
    required: one off hour alone is one bad hour, not a sleep pattern.
    """
    answered = [0] * 24
    total = [0] * 24
    for row in rows:
        if not isinstance(row, dict) or not _nonnegative_number(row.get("ts")):
            continue
        ts = row["ts"]
        if ts < lo or ts >= hi:
            continue
        result = (row.get("devices") or {}).get(name) if isinstance(row.get("devices"), dict) else None
        if not isinstance(result, dict):
            continue  # the device was not in this row: no reading, not a silence
        hour = time.gmtime(ts).tm_hour
        total[hour] += 1
        if device_ping_answered(result):
            answered[hour] += 1
    if sum(total) < SLEEP_BAND_MIN_ROWS * 2:
        return None, False
    awake = [h for h in range(24) if total[h] >= SLEEP_BAND_MIN_ROWS
             and answered[h] / total[h] >= SLEEP_HOUR_AWAKE]
    if not awake:
        return None, True
    best_start, best_len = awake[0], 1
    for h in awake:
        length = 0
        while length < 24 and (h + length) % 24 in awake:
            length += 1
        if length > best_len:
            best_start, best_len = h, length
    band = {(best_start + k) % 24 for k in range(best_len)}
    edge = {(best_start - 1) % 24, (best_start + best_len) % 24}
    rest = [h for h in range(24) if h not in band and h not in edge
            and total[h] >= SLEEP_BAND_MIN_ROWS]
    rest_rows = sum(total[h] for h in rest)
    rest_answered = sum(answered[h] for h in rest)
    if len(rest) < 2 or rest_answered / rest_rows > SLEEP_HOUR_ASLEEP:
        return None, True
    return (best_start, best_len), True


def device_sleep_pattern(rows, name, now, horizon=86400.0):
    """`looks asleep (answers 04 to 21Z)` for a device whose silence follows a daily rhythm, else "".

    The iMac answers every ping through the day and almost none at night: its silent runs are
    one nightly sleep, not four faults. The strip in the window shows that rhythm, but the run
    history is the line a person reads first, so it says the pattern in words too. The state
    stays UNKNOWN; only the wording changes. The usual awake hours are learned from complete
    UTC days before today (up to SLEEP_LOOKBACK_DAYS), not the rolling 24 h: while the device is
    silent this morning, a rolling window rewrites its usual 04Z wake to 07Z, 08Z, 09Z as each
    hour passes and always calls the silence normal sleep (live iMac-Rozalia 2026-12-16). When
    no earlier day has enough readings, the last horizon seconds are used instead. If the device
    is still failing now inside its usual awake band, the phrase names that: `; silent at 08Z
    past its usual wake hour`. "" when the log is too short to tell, when no contiguous band of
    hours is fully awake, or when the rest of the day is not clearly asleep (a lossy device is
    not a sleeping one).
    """
    day_start = now - (now % 86400)
    band, enough = _sleep_band(rows, name, day_start - SLEEP_LOOKBACK_DAYS * 86400, day_start)
    if not enough:
        band, _ = _sleep_band(rows, name, now - horizon, now + 1)
    if band is None:
        return ""
    best_start, best_len = band
    end = (best_start + best_len - 1) % 24
    span = f"{best_start:02d}Z" if best_len == 1 else f"{best_start:02d} to {end:02d}Z"
    phrase = f"looks asleep (answers {span})"
    cur_h = time.gmtime(now).tm_hour
    if cur_h in {(best_start + k) % 24 for k in range(best_len)}:
        newest = None
        for row in rows:
            if (isinstance(row, dict) and _nonnegative_number(row.get("ts"))
                    and row["ts"] <= now):
                result = (row.get("devices") or {}).get(name) if isinstance(row.get("devices"), dict) else None
                if isinstance(result, dict):
                    newest = (row["ts"], result)
        if (newest is not None and now - newest[0] <= DEVICE_GAP_S
                and not device_ping_answered(newest[1])):
            phrase += f"; silent at {cur_h:02d}Z past its usual wake hour"
    return phrase


def device_outage_phrase(rows, name, now, horizon=86400.0, paused=None):
    """Silent-ping runs for one device in the last horizon seconds, in plain words ("" when none).

    The newest row can be GREEN while the device was silent for hours before it; this keeps that
    history visible without turning an answering device into a failure. A run is consecutive failed
    samples; its length is the span between its first and last failed sample. A gap of more than
    DEVICE_GAP_S between two samples was not measured, so it never extends a run: the run ends at
    its last failed sample before the gap.
    """
    runs = []
    start = end = None
    run_off_wifi = False
    prev = None
    for row in rows:
        if not isinstance(row, dict) or not _nonnegative_number(row.get("ts")):
            continue
        ts = row["ts"]
        if ts > now or now - ts > horizon:
            continue
        if prev is not None and ts - prev > DEVICE_GAP_S and start is not None:
            runs.append((start, end, run_off_wifi))
            start = None
        prev = ts
        result = (row.get("devices") or {}).get(name) if isinstance(row.get("devices"), dict) else None
        if not isinstance(result, dict):
            continue
        if not device_ping_answered(result):
            if start is None:
                start = ts
            end = ts
            run_off_wifi = result.get("wifi") == "ABSENT"
        elif start is not None:
            runs.append((start, end, run_off_wifi))
            start = None
    # Keep the run state from the scan: a recent failure is not still open if a later
    # successful sample closed it. Age only bounds an actually open run.
    open_run = start is not None and end >= now - DEVICE_GAP_S
    if start is not None:
        runs.append((start, end, run_off_wifi))
    if not runs:
        return ""
    longest_h = max(e - s for s, e, _off in runs) / 3600
    if open_run:
        # The run list is clipped to the horizon, so its start is the window edge when a
        # silence with no answer in view is older than 24 h. That clock moves forward on
        # every read and contradicts the head's true start; name the real open-run start.
        true_start = device_open_silence_start(rows, name, now)
        last = f"still running since {since_clock(true_start if true_start is not None else runs[-1][0], now)}"
    else:
        last = f"last ended {since_clock(runs[-1][1], now)}"
    noun = "run" if len(runs) == 1 else "runs"
    # A run the router reports as the device absent from Wi-Fi is explained by that absence,
    # not by a probe pause. A remaining run with no containment pause logged across it is an
    # unexplained silence, never a calm line.
    # The runs are known before any wording, so look their pauses up concurrently: each lookup
    # waits on its own subprocess (a journal read), and a cold draw otherwise pays them serially
    # (~0.5 s each). A lookup that raises is unchecked, NOT "no trip logged": containment_pause
    # raises on a failed journal read, and counting that failure as a verified absence would make
    # a dead journal read as N unexplained silences — fast, confident, and wrong. Verified
    # absences and failed checks are therefore counted and worded separately.
    off_wifi = sum(1 for _s, _e, off in runs if off)
    pending = [(s, e) for s, e, off in runs if not off]
    if paused is None:
        unexplained, unchecked = len(pending), 0
    elif not pending:
        unexplained, unchecked = 0, 0
    elif len(pending) == 1:
        try:
            unexplained, unchecked = (0, 0) if paused(pending[0][0], pending[0][1]) else (1, 0)
        except Exception:  # noqa: BLE001 - one bad lookup must not blank the device line
            unexplained, unchecked = 0, 1
    else:
        def _lookup(run):
            try:
                return paused(run[0], run[1]), False
            except Exception:  # noqa: BLE001 - one bad lookup must not blank the device line
                return None, True
        with ThreadPoolExecutor(max_workers=min(len(pending), PAUSE_POOL_MAX)) as pool:
            results = list(pool.map(_lookup, pending))
        unexplained = sum(1 for pause, bad in results if not pause and not bad)
        unchecked = sum(1 for _pause, bad in results if bad)
    why_parts = []
    if off_wifi:
        why_parts.append(f"{off_wifi} off the Wi-Fi")
    if unchecked and unexplained:
        why_parts.append(f"{unexplained} with no containment trip logged, UNKNOWN not calm; "
                         f"{unchecked} not checked (pause lookup failed), UNKNOWN not calm")
    elif unchecked:
        why_parts.append(f"{unchecked} not checked (pause lookup failed), UNKNOWN not calm")
    elif unexplained:
        why_parts.append(f"{unexplained} with no containment trip logged, UNKNOWN not calm")
    elif pending:
        why_parts.append("each inside a containment pause" if not off_wifi
                         else f"{len(pending)} inside a containment pause")
    why = ("; " + "; ".join(why_parts)) if why_parts else ""
    # The nightly-rhythm note goes beside the run history: four runs of one night's sleep
    # read as four faults without it. It never replaces the UNKNOWN wording above.
    sleep = device_sleep_pattern(rows, name, now, horizon)
    sleep_txt = f"; {sleep}" if sleep else ""
    return (f"{name} silent in {len(runs)} {noun} over the last 24 h (longest {longest_h:.1f} h, "
            f"{last}{why}){sleep_txt}")


def device_ping_steady_answered(result):
    """Whether the spaced pass measured a reply, whatever the burst pass did.

    The producer stores the spaced figures beside the burst's even when the burst
    got no reply (device_ping_steady_fields keys off the spaced decode alone), so
    a burst failure with a usable spaced pass is a device that answered, badly —
    live 2026-12-15 iPad-Rozalia: burst 100% loss, spaced pass 40 ms at 74% loss,
    while the detector said "no reply" and "last answered" an earlier run.
    """
    if not isinstance(result, dict) or not any(key in result for key in STEADY_FIELDS):
        return False
    avg = result.get("steady_avg_ms")
    loss = result.get("steady_loss_pct")
    return _nonnegative_number(avg) and _nonnegative_number(loss) and loss < 100.0


def device_ping_answered(result):
    """Whether either ping pass measured a reply: a usable burst, or a usable spaced pass."""
    return device_ping_reply_problem(result) is None or device_ping_steady_answered(result)


def device_ping_plain_problem(result):
    """The reply problem in plain words for the window and the detector alike.

    When the kernel's neighbour state says ARP got no answer, the device is silent on the LAN (asleep,
    off, or firewalled), not a fault on our side, so say that instead of echoing "no reply (no reply)".
    A device the newest router read does not list has left the Wi-Fi: it keeps its own words, because
    "no ARP answer" alone reads the same for a powered-on device that dropped ARP.
    """
    problem = _device_ping_base_problem(result)
    if problem is None:
        return None
    if isinstance(result, dict) and result.get("wifi") == "ASSOCIATED":
        # Associated on the router yet silent on the LAN: present, probably asleep, not gone.
        problem += ", still on Wi-Fi"
    return problem


def _device_ping_base_problem(result):
    problem = device_ping_reply_problem(result)
    if problem is None:
        return None
    if device_ping_steady_answered(result):
        # The burst got nothing but the spaced pass measured replies: the device
        # answered, badly. Naming it silent would contradict the row's own figures.
        return (f"burst pass got no reply, spaced pass answered "
                f"({result['steady_loss_pct']:.0f}% loss spaced out)")
    if isinstance(result, dict) and result.get("tcp_alive") is True:
        # Both ping passes silent, yet the device's own stack refused a TCP connect: it is
        # reachable and only drops ICMP (iPad-Rozalia, 2026-12-15: ARP and TCP answered, 81%
        # of spaced echoes lost). Calling it dead would be wrong; calling it healthy would
        # also be wrong, since the ping that would show its loss never came back.
        return "reachable, but not answering ICMP"
    neigh = result.get("neigh") if isinstance(result, dict) else None
    if neigh in ("FAILED", "INCOMPLETE"):
        if result.get("wifi") == "ABSENT":
            # Off the Wi-Fi entirely: the household reads this as "the device left", never as a fault
            # on our side, and never mixed up with an associated-but-silent device.
            return "off the Wi-Fi (not listed by the router) and not answering the LAN"
        return "not answering the LAN (no ARP answer)"
    if neigh == "PROBE":
        # The kernel is still actively probing for it: not a verdict yet, and not "no reply (no reply)".
        return "not answering the LAN yet (ARP still probing)"
    return problem


def device_ping_reply_problem(result):
    """Describe a failed or malformed reply, or return None for a usable measurement."""
    if not isinstance(result, dict):
        return "unreadable ping result"
    if result.get("ok") is False:
        why = result.get("why")
        if isinstance(why, str) and why and why != "no reply":
            return f"no reply ({why})"
        return "no reply"
    avg = result.get("avg_ms")
    loss = result.get("loss_pct")
    if result.get("ok") is not True:
        return "unreadable ping result"
    if not _nonnegative_number(avg) or not _nonnegative_number(loss) or loss >= 100:
        return "unreadable ping result"
    return None


def stderr_summary(stderr, limit=120):
    """First ``limit`` characters of a failed probe's stderr, stripped."""
    return (stderr or "").strip()[:limit]


def process_start(pid):
    """Epoch seconds at which the live process with this pid started (None when unreadable).  The kernel
    keeps this across os.execv, so a view that reloads itself in place keeps its start time."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        fields = stat.rsplit(")", 1)[1].split()
        ticks = int(fields[19])  # field 22 (starttime), counted after the parenthesised command name
        btime = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines()
                     if line.startswith("btime "))
        return btime + ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError, StopIteration):
        return None


ICMP_ECHO_REQUEST = 8
ICMP_ECHO_REPLY = 0
ICMP_PER_ECHO_TIMEOUT_S = 2.0


def icmp_echo(address, count, interval=1.0, *, clock=time.monotonic):
    """Send `count` ICMP echo requests in-process and return the same shape as decode_ping.

    The iputils ping binary drops capabilities with setuid() even when it has none, which makes
    the process non-dumpable; the fail-closed drift-across-sites probe then treats its unit's
    /proc entry as unreadable during every ping pass. An unprivileged ICMP datagram socket
    (net.ipv4.ping_group_range covers every uid here) sends the same echoes from this already
    dumpable process, with no child: {ok, loss_pct, avg_ms, max_ms} on a reply, or {ok: False,
    why} when the socket cannot run or nothing answered. Echoes start `interval` apart and each
    waits up to ICMP_PER_ECHO_TIMEOUT_S, with a total deadline of count*interval + that wait.
    """
    if count <= 0:
        return {"ok": False, "why": "ping output unreadable"}
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except OSError as exc:
        return {"ok": False, "why": f"ping did not run: {type(exc).__name__}"}
    identifier = os.getpid() & 0xFFFF
    start = clock()
    deadline = start + count * max(interval, 0.0) + ICMP_PER_ECHO_TIMEOUT_S
    pending: dict[int, float] = {}
    rtts: list[float] = []
    sent = 0
    try:
        sock.setblocking(False)
        next_seq = 1
        while True:
            now = clock()
            if now >= deadline:
                break
            if next_seq <= count and now >= start + (next_seq - 1) * interval:
                packet = struct.pack("!BBHHH", ICMP_ECHO_REQUEST, 0, 0, identifier,
                                     next_seq & 0xFFFF) + b"mishe-network-probe"
                try:
                    sock.sendto(packet, (address, 0))
                except OSError as exc:
                    return {"ok": False, "why": f"ping did not run: {type(exc).__name__}"}
                pending[next_seq] = now
                sent += 1
                next_seq += 1
                continue
            if sent >= count and not pending:
                break
            # A pending echo older than the per-echo wait is unanswered; drop it.
            expired = [seq for seq, at in pending.items() if now - at >= ICMP_PER_ECHO_TIMEOUT_S]
            for seq in expired:
                del pending[seq]
            wait = deadline - now
            if next_seq <= count:
                wait = min(wait, max(0.0, start + (next_seq - 1) * interval - now))
            if pending:
                wait = min(wait, max(0.0, min(pending.values()) + ICMP_PER_ECHO_TIMEOUT_S - now))
            try:
                ready, _, _ = select.select([sock], [], [], wait)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                data, _ = sock.recvfrom(2048)
            except BlockingIOError:
                continue
            except OSError:
                continue
            if len(data) < 8 or data[0] != ICMP_ECHO_REPLY or data[1] != 0:
                continue
            seq = struct.unpack("!H", data[6:8])[0]
            asked_at = pending.pop(seq, None)
            if asked_at is not None:
                rtts.append((clock() - asked_at) * 1000.0)
    finally:
        sock.close()
    if sent == 0:
        return {"ok": False, "why": "ping did not run: Timeout"}
    loss_pct = round((sent - len(rtts)) * 100.0 / sent, 3)
    if not rtts:
        return {"ok": False, "loss_pct": loss_pct, "why": "no reply"}
    return {
        "ok": True,
        "loss_pct": loss_pct,
        "avg_ms": round(sum(rtts) / len(rtts), 3),
        "max_ms": round(max(rtts), 3),
    }


PING_RTT_LINE = re.compile(r"=\s*([\d.]+)/([\d.]+)/([\d.]+)")
PING_LOSS_LINE = re.compile(r"(\d+(?:\.\d+)?)% packet loss")


def decode_ping(stdout, returncode):
    """{"ok", "loss_pct", "avg_ms", "max_ms"} from ping output, or {"ok": False, "why": ...}.

    A reply that carries no round-trip figures is not a pass: it is reported as not ok.
    """
    loss = PING_LOSS_LINE.search(stdout)
    rtt = PING_RTT_LINE.search(stdout)
    if loss is None:
        return {"ok": False, "why": "ping output unreadable"}
    loss_pct = float(loss.group(1))
    if rtt is None or loss_pct >= 100.0:
        return {"ok": False, "loss_pct": loss_pct, "why": "no reply"}
    return {
        "ok": True,
        "loss_pct": loss_pct,
        "avg_ms": float(rtt.group(2)),
        "max_ms": float(rtt.group(3)),
    }

ENDPOINT_TARGET_LINE = re.compile(r"^@@TARGET (\S+)$", re.MULTILINE)
ENDPOINT_HANDSHAKE_LINE = re.compile(r"^@@HANDSHAKE (\S+)$", re.MULTILINE)
ENDPOINT_APPCONNECT_LINE = re.compile(r"^appconnect=([0-9.]+) code=(\d+)$", re.MULTILINE)
DIRECT_HANDSHAKE_LINE = re.compile(r"^@@DIRECT (\S+)$", re.MULTILINE)


def _decode_handshake_blocks(stdout, marker):
    """{label: handshake_ms} for each `marker` block holding one curl appconnect line.

    A block whose curl line is missing, did not complete the TLS handshake (code 000 / zero
    time), or cannot be read maps to None rather than a calm number.
    """
    marks = list(marker.finditer(stdout))
    out = {}
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(stdout)
        block = stdout[mark.end():end]
        ms = None
        match = ENDPOINT_APPCONNECT_LINE.search(block)
        if match:
            try:
                seconds = float(match.group(1))
                code = int(match.group(2))
            except ValueError:
                seconds, code = 0.0, 0
            if code > 0 and seconds > 0:
                ms = round(seconds * 1000.0, 1)
        out[mark.group(1)] = ms
    return out


def decode_endpoint_handshake(stdout):
    """Direct TLS handshake time per endpoint from the router's `curl --interface eth0` blocks.

    The producer prints "@@HANDSHAKE <ip>" before one curl line
    `appconnect=<seconds> code=<http code>` aimed at that endpoint outside the tunnel.
    Returns {target: handshake_ms} with handshake_ms None when the block is missing, the
    TLS handshake did not complete (code 000 / zero time), or the line cannot be read;
    an empty dict when the output carries no handshake blocks at all.
    """
    return _decode_handshake_blocks(stdout, ENDPOINT_HANDSHAKE_LINE)


def decode_direct_handshake(stdout):
    """Direct TLS handshake time per ordinary host from the router's `curl --interface eth0` blocks.

    Same shape as :func:`decode_endpoint_handshake`, keyed by the `@@DIRECT <host>` marker the
    producer prints before one curl line to an ordinary site outside the tunnel; an empty dict
    when the output carries no direct-host blocks.
    """
    return _decode_handshake_blocks(stdout, DIRECT_HANDSHAKE_LINE)


def decode_endpoint_pings(stdout, packets):
    """Endpoint round trips from the router's per-target eth0 ping blocks.

    The producer's remote prints "@@TARGET <ip>" before each `ping -I eth0` summary.
    Returns [{target, avg_ms, loss, packets}] with avg_ms None when a target did not
    answer (100% loss or no round-trip line) — the shape the window's PAPERVPN END
    line reads. ValueError when no target block is present at all.
    """
    marks = list(ENDPOINT_TARGET_LINE.finditer(stdout))
    if not marks:
        raise ValueError("no endpoint target blocks in router output")
    out = []
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(stdout)
        decoded = decode_ping(stdout[mark.end():end], 0)
        out.append({
            "target": mark.group(1),
            "avg_ms": decoded.get("avg_ms"),
            "loss": decoded.get("loss_pct"),
            "packets": packets,
        })
    return out


STEADY_FIELDS = ("steady_loss_pct", "steady_avg_ms", "steady_max_ms")


def device_ping_steady_fields(decoded):
    """A decoded spaced ping pass mapped onto the prefixed keys, for storing beside the burst's.

    The burst pass in :func:`decode_ping` sends its echoes back to back, one second apart by
    default, so its average is dominated by rare multi-hundred-millisecond hits: a burst that lands
    on one spike reads "172 ms avg" on a link that answers in under 1 ms the rest of the time. The
    spaced pass sends one echo every quarter second, well beyond one round trip, so its average is
    the link the device actually lives on.

    Only the prefixed keys cross this boundary: the caller already holds the burst pass's verdict,
    and copying the spaced pass's verdict over it would let a failed spaced pass hide a successful
    burst's reply, or the reverse. A pass that did not run still records its keys with null values,
    so a later reader tells "not measured here" from a real answer.
    """
    if not isinstance(decoded, dict):
        decoded = {"ok": False, "why": "ping output unreadable"}
    answered = decoded.get("ok") is True
    return {
        "steady_loss_pct": decoded.get("loss_pct") if answered else None,
        "steady_avg_ms": decoded.get("avg_ms") if answered else None,
        "steady_max_ms": decoded.get("max_ms") if answered else None,
    }


def device_ping_steady_history(rows, name, now, horizon=3600.0, gap=None):
    """One device's spaced-pass averages over the last horizon, oldest first, with None gaps.

    The spaced pass answers once per producer run, so a row that ran without it is a measurement
    we do not have: it records None rather than being dropped, and the window can then say how many
    readings it is looking at instead of flattening a timed-out probe into a fast number. A gap
    longer than `gap` between two rows means the producer was not running (a quiet host, a paused
    plant), so the rows on either side are not one series: only the newest run is returned, because
    that is the series the current trend describes. Walking oldest-first and stopping at the first
    gap used to return the OLD run and discard the fresh one (review of f37dd8f4, 2026-12-08).
    """
    gap = DEVICE_GAP_S if gap is None else gap
    usable = [row for row in rows
              if isinstance(row, dict) and _nonnegative_number(row.get("ts"))
              and row["ts"] <= now and now - row["ts"] <= horizon]
    if not usable:
        return []
    newest = max(row["ts"] for row in usable)
    values, previous = [], None
    for row in sorted(usable, key=lambda row: row["ts"]):
        if previous is not None and row["ts"] - previous > gap:
            values = []  # the series restarted: readings before the break are not this one
        previous = row["ts"]
        result = (row.get("devices") or {}).get(name)
        result = result if isinstance(result, dict) else {}
        value = result.get("steady_avg_ms")
        if device_ping_steady_problem(result) is None and _nonnegative_number(value):
            # Keep the max spike beside it so a slow reading is never hidden by a good average.
            values.append((row["ts"], value, result.get("steady_max_ms")))
        else:
            values.append((row["ts"], None, None))
    return [v for v in values if newest - v[0] <= horizon]


def device_ping_steady_problem(result):
    """Why the steady pass is unusable, or None when it is a usable measurement.

    Never a verdict about the device: only whether the pass ran and answered. A row written before
    the spaced pass existed, and a row whose spaced pass never ran, are named apart from a spaced
    pass that ran and returned nonsense, because the first two are "not measured here" and the third
    is a broken measurement.
    """
    if not isinstance(result, dict) or not any(key in result for key in STEADY_FIELDS):
        return "no steady pass"
    avg = result.get("steady_avg_ms")
    loss = result.get("steady_loss_pct")
    if not _nonnegative_number(avg) or not _nonnegative_number(loss) or loss >= 100.0:
        # No usable spaced figures. When the burst also failed, the spaced pass
        # got no reply either; keep that words apart from unreadable figures.
        if result.get("ok") is not True and avg is None and loss is None:
            return "no reply"
        return "steady pass unreadable"
    return None


# A device that answers but drops most echoes is invisible to a reach detector: it is GREEN
# while a household device is barely usable. Attention needs both halves, sustained loss and a
# clean comparison, so one overloaded band is not blamed on the device and one bad run is not
# called sustained.
SUSTAINED_LOSS_MIN = 70.0     # median spaced loss (%) over the horizon
SUSTAINED_LOSS_HORIZON_S = 7 * 3600
SUSTAINED_LOSS_MIN_ROWS = 12  # fewer usable spaced readings than this: no honest median
PEER_LOSS_MAX = 30.0         # comparison devices at or above this are not clean


def device_median_steady_loss(rows, name, now, horizon=SUSTAINED_LOSS_HORIZON_S, gap=None):
    """(median spaced loss %, usable readings) for one device over the horizon, or (None, 0).

    Same newest-run series rule as device_ping_steady_history: a gap longer than DEVICE_GAP_S
    means the producer was not running, so only the run after the last gap is counted, and only
    readings where the spaced pass was usable enter the median.
    """
    gap = DEVICE_GAP_S if gap is None else gap
    usable = [row for row in rows
              if isinstance(row, dict) and _nonnegative_number(row.get("ts"))
              and row["ts"] <= now and now - row["ts"] <= horizon]
    if not usable:
        return None, 0
    losses, previous = [], None
    for row in sorted(usable, key=lambda row: row["ts"]):
        if previous is not None and row["ts"] - previous > gap:
            losses = []  # the series restarted: readings before the break are not this one
        previous = row["ts"]
        result = (row.get("devices") or {}).get(name)
        if device_ping_steady_problem(result) is None:
            losses.append(result["steady_loss_pct"])
    if not losses:
        return None, 0
    losses.sort()
    mid = len(losses) // 2
    median = losses[mid] if len(losses) % 2 else (losses[mid - 1] + losses[mid]) / 2
    return median, len(losses)


SUSTAINED_BLOCK_MIN_ROWS = 6  # a trailing high-loss block shorter than this is a moment, not a session


def device_steady_loss_session(rows, name, now, horizon=SUSTAINED_LOSS_HORIZON_S, gap=None):
    """(median loss %, readings, oldest ts) of the open high-loss session, or (None, 0, None).

    The 7 h median above hides a session younger than the horizon: on 2026-12-22 the iPad's
    spaced pass read 70-93% from 00:15Z on, but twelve hours held enough clean readings from
    before that to pull the median to 5%, so nothing was said while the device was barely
    usable. This measures the session itself: the trailing block of usable readings whose
    loss is at or above SUSTAINED_LOSS_MIN, counted back from the newest reading in the same
    newest run (a gap ends it, like the median). One clean reading ends the block, so a
    recovered device reports nothing rather than its last bad hour.
    """
    gap = DEVICE_GAP_S if gap is None else gap
    usable = [row for row in rows
              if isinstance(row, dict) and _nonnegative_number(row.get("ts"))
              and row["ts"] <= now and now - row["ts"] <= horizon]
    if not usable:
        return None, 0, None
    series, previous = [], None
    for row in sorted(usable, key=lambda row: row["ts"]):
        if previous is not None and row["ts"] - previous > gap:
            series = []  # the series restarted: readings before the break are not this one
        previous = row["ts"]
        result = (row.get("devices") or {}).get(name)
        if device_ping_steady_problem(result) is None:
            series.append((row["ts"], result["steady_loss_pct"]))
    block = []
    for ts, loss in reversed(series):
        if loss < SUSTAINED_LOSS_MIN:
            break
        block.append((ts, loss))
    if len(block) < SUSTAINED_BLOCK_MIN_ROWS:
        return None, 0, None
    block.reverse()
    losses = sorted(loss for _ts, loss in block)
    mid = len(losses) // 2
    median = losses[mid] if len(losses) % 2 else (losses[mid - 1] + losses[mid]) / 2
    return median, len(block), block[0][0]


INTERMITTENT_LOSS_WINDOW = 12   # newest usable spaced readings considered
INTERMITTENT_LOSS_MIN_COUNT = 6  # at least half of the window at or above the floor
INTERMITTENT_LOSS_FLOOR = 50.0   # a pass losing at least half its echoes is lossy


def device_intermittent_steady_loss(rows, name, now, horizon=SUSTAINED_LOSS_HORIZON_S,
                                    gap=None, window=INTERMITTENT_LOSS_WINDOW,
                                    min_lossy=INTERMITTENT_LOSS_MIN_COUNT):
    """(median loss %, lossy count, window count, span seconds) for an oscillating device.

    A device whose Wi-Fi power save drops echoes on some passes and answers cleanly on
    others defeats both measures above: clean passes pull the 7 h median down, and one
    clean pass ends the trailing session. Live 2026-12-27 the iPad read 70-85% spaced
    loss in 6 of its last 12 passes (05:57-06:34Z), the 24 h median was 68% while the
    7 h median was 0%. Count passes at or above INTERMITTENT_LOSS_FLOOR (half the
    echoes lost) among the newest `window` usable readings of the newest run (same gap
    rule); at least `min_lossy` of them names the condition instead of letting one
    clean pass read as recovery. The floor sits below SUSTAINED_LOSS_MIN so a 50-69%
    pass in an otherwise 70%+ oscillating stretch cannot silently clear the clause
    (live 2026-12-27 07:09Z: one 50% pass took the 6-of-12 >=70 count to 5 while 8 of
    the 12 passes were >=50%). The median is of the lossy passes in that window.
    Returns (None, 0, 0, 0) when the run holds fewer than `window` usable readings or
    fewer than `min_lossy` are lossy.
    """
    gap = DEVICE_GAP_S if gap is None else gap
    usable = [row for row in rows
              if isinstance(row, dict) and _nonnegative_number(row.get("ts"))
              and row["ts"] <= now and now - row["ts"] <= horizon]
    if not usable:
        return None, 0, 0, 0.0
    series, previous = [], None
    for row in sorted(usable, key=lambda row: row["ts"]):
        if previous is not None and row["ts"] - previous > gap:
            series = []  # the series restarted: readings before the break are not this one
        previous = row["ts"]
        result = (row.get("devices") or {}).get(name)
        if device_ping_steady_problem(result) is None:
            series.append((row["ts"], result["steady_loss_pct"]))
    if len(series) < window:
        return None, 0, 0, 0.0
    recent = series[-window:]
    lossy = sorted(loss for _ts, loss in recent if loss >= INTERMITTENT_LOSS_FLOOR)
    if len(lossy) < min_lossy:
        return None, 0, 0, 0.0
    mid = len(lossy) // 2
    median = lossy[mid] if len(lossy) % 2 else (lossy[mid - 1] + lossy[mid]) / 2
    return median, len(lossy), len(recent), recent[-1][0] - recent[0][0]

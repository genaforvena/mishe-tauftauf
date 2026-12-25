#!/usr/bin/env python3
"""Router reading for the network window: per-device Wi-Fi signal, uplink state and uptime.

Read-only. One `ssh router` run prints uptime, both radios' client lists, the DHCP leases (for
names) and the WAN status; nothing on the router is changed. Every run appends one row to
SITE/network/router.jsonl, failed runs included, so a dead probe shows as UNKNOWN, never as a calm
network.

Privacy: a client is identified by a short hash of its MAC; the name is the hostname the household's
own DHCP lease gives it (or "unnamed device"). No addresses, no traffic content. Rows older than two
days are dropped on write, so the file stays small.

After a router restart the first read also saves the router's boot evidence (logread, dmesg, cmdline)
to SITE/network/router-boot-<UTC>.log, read-only: the logread ring holds only ~14 minutes, so the
next 5-minute read is the last reliable moment to keep why the router went down. Only the newest
BOOT_LOGS_KEEP files are kept.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import network_boundary as nb

SITE = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
LOG_NAME = "router.jsonl"
KEEP_S = 2 * 86400
TIMEOUT_S = 20
COOLDOWN_S = 900  # after an over-limit full read, do not run this full router pass again for this long
FRESH_BOOT_S = 600  # a boot younger than this has no saved evidence yet when no earlier read is kept
BOOT_LOGS_KEEP = 20
BOOT_TIMEOUT_S = 20
BANDS = dict(nb.RADIO_BANDS)  # radio name -> GHz; ra0 is the 2.4 GHz radio, rax0 the 5 GHz one

BOOT_REMOTE = (
    'echo "=== UPTIME ==="; cat /proc/uptime 2>/dev/null; '
    'echo "=== CMDLINE ==="; cat /proc/cmdline 2>/dev/null; '
    'echo "=== LOGREAD ==="; nice -n 10 logread 2>/dev/null; '
    'echo "=== DMESG ==="; nice -n 10 dmesg 2>/dev/null; '
    'echo "=== PSTORE ==="; ls -la /sys/fs/pstore 2>/dev/null'
)
REMOTE = (
    'echo "UPTIME $(cut -d" " -f1 /proc/uptime)"; '
    f"for d in {' '.join(name for name, _band in nb.RADIO_BANDS)}; do echo \"RADIO $d\"; "
    "iwinfo $d info 2>/dev/null | grep -E 'Channel:|Noise:'; "
    "iwinfo $d assoclist 2>/dev/null; "
    "iwpriv $d stat 2>/dev/null | grep -E 'Tx success|Tx fail count|Rx success|Rx with CRC|CurrentTemperature'; done; "
    # How crowded the band is, from the router's own survey: one line per radio with the
    # channel it sits on and the survey's channel histogram (ch:count pairs), so the decoder
    # can count both APs on our channel and APs on other channels inside our channel's
    # spectrum. The receive-CRC counter counts every frame the radio receives, neighbours
    # included, so this lets a reader weigh a high CRC share; read-only survey.
    "echo SURVEY; for d in " + ' '.join(name for name, _band in nb.RADIO_BANDS) + "; do "
    "ch=$(iwinfo $d info 2>/dev/null | sed -n 's/.*Channel: *\\([0-9]*\\).*/\\1/p'); "
    "hist=$(iwpriv $d get_site_survey 2>/dev/null | awk 'NR>2 && $2 ~ /^[0-9]+$/ "
    "{c[$2]++} END{for(k in c) printf \"%s:%s \", k, c[k]}'); "
    "if [ -z \"$hist\" ]; then echo \"$d ${ch:-none}\"; else echo \"$d ${ch:-none} $hist\"; fi; done; "
    'echo LEASES; cat /tmp/dhcp.leases 2>/dev/null; echo WAN; '
    'ubus call network.interface.wan status 2>/dev/null; echo LOAD; cat /proc/loadavg 2>/dev/null; '
    'grep -E "^MemAvailable:" /proc/meminfo 2>/dev/null; echo TOP; top -b -n1 2>/dev/null | sed -n "/PID/{n;p;q}"; '
    'echo LINKS; ip -s link show 2>/dev/null; '
    'echo VPN; if ps w >/dev/null 2>&1; then echo PS_OK; ps w 2>/dev/null | grep "[s]ing-box" | head -1; fi; '
    "ip -br link show tun0 2>/dev/null; "
    # The tunnel's own byte counters: "up" alone cannot tell a carrying tunnel from one that routes
    # nothing. Kernel counters, read-only; absent when tun0 does not exist, and then the row says None.
    'for f in rx_bytes tx_bytes; do echo "TUN0_STAT $f $(cat /sys/class/net/tun0/statistics/$f 2>/dev/null)"; done; '
    # TCP segments out and retransmitted: a link can show zero errors while TCP over the tunnel
    # spends most of its segments repeating them. The raw Tcp: header and value lines go out as they
    # are and the decoder picks columns by name: reading by position once recorded InSegs as
    # "out_segs" and OutSegs as "retrans_segs" (the header's own Tcp: field is column 1), which made
    # the window show inbound/outbound as a retransmission share.
    'echo TCP; awk "NR==1{next} \\$0 ~ /^Tcp:/{print; getline; print}" /proc/net/snmp 2>/dev/null; '
    'echo PHY; dev=$(ip route show default | sed -n "s/.* dev \\([^ ]*\\).*/\\1/p" | head -1); '
    'echo "device $dev"; for f in speed duplex carrier_up_count carrier_down_count; do '
    'echo "$f $(cat /sys/class/net/$dev/$f 2>/dev/null)"; done; '
    # The WAN counter read is a count without a scale: 355 receive drops an hour
    # means nothing until the packets received are beside it. Same interface,
    # same read, kernel counters, read-only.
    'for f in rx_packets rx_dropped; do echo "WAN_STAT $f $(cat /sys/class/net/$dev/statistics/$f 2>/dev/null)"; done'
)


def client_id(mac):
    """A short, stable, non-reversible id for a MAC address."""
    return hashlib.sha256(mac.lower().encode()).hexdigest()[:8]


def parse(stdout):
    """Decode the router's combined output into a row body. ValueError when the output is not what we asked for."""
    return nb.decode_router_output(stdout, BANDS, client_id)


def _row(now, body=None, error=None):
    row = {"ts": round(now, 1), "ok": body is not None}
    if body is not None:
        row.update(body)
    else:
        row["error"] = error
    return row


def backoff_reason(rows, now):
    """Why this pass should not ssh the router yet, or None. The newest row that carries a router load
    decides: if it was over the self-limit less than COOLDOWN_S ago, the probe holds off (a skipped row
    carries no load, so it never hides the last real reading)."""
    for row in reversed(rows):
        rl = row.get("router_load")
        if not isinstance(rl, dict):
            continue
        over = nb.router_over_limit(rl)
        age = now - row.get("ts", now)
        if over and age < COOLDOWN_S:
            return (f"skipped: router over its self-limit at the last read (load {rl.get('load_5m', rl.get('load_1m'))}"
                    f" (5 min), free RAM {rl.get('mem_available_mb')} MB); next read after {COOLDOWN_S // 60} min")
        return None
    return None


def last_load_row(rows):
    """The newest row that carries a real router load, or None. Skipped rows use it so the window can
    still say what the router last read, and how old that reading is, while the probe holds off."""
    for row in reversed(rows):
        if isinstance(row.get("router_load"), dict):
            return row
    return None


def last_uptime(rows):
    """(uptime_s, row) of the newest good read, or (None, None)."""
    for row in reversed(rows):
        if row.get("ok") and isinstance(row.get("uptime_s"), (int, float)):
            return row["uptime_s"], row
    return None, None


def boot_capture_needed(rows, uptime):
    """True when this good read shows a boot whose evidence has not been saved yet.

    A step backwards in uptime is a restart (same rule the view's router_reboots uses). With no
    earlier good read kept, a router still in its first FRESH_BOOT_S counts. A failed capture is
    retried once per read while that boot is still fresh, so one ssh hiccup does not lose the
    evidence; a saved capture is not repeated.
    """
    prev_up, prev = last_uptime(rows)
    if not isinstance(uptime, (int, float)):
        return False
    if prev is None:
        return 0 <= uptime < FRESH_BOOT_S
    if uptime < prev_up:
        return True
    return bool(prev.get("boot_log_error")) and uptime - prev_up < FRESH_BOOT_S


def capture_boot(home, now):
    """Read and save the router's boot evidence. Returns (file name, None) or (None, error)."""
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", BOOT_REMOTE],
                           capture_output=True, text=True, timeout=BOOT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, type(exc).__name__ + ": " + str(exc)[:120]
    if r.returncode != 0:
        return None, f"ssh exit {r.returncode}: " + nb.stderr_summary(r.stderr)
    if "=== UPTIME ===" not in r.stdout:
        return None, "boot capture output has no UPTIME section"
    name = "router-boot-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + ".log"
    d = home / "network"
    d.mkdir(parents=True, exist_ok=True)
    header = ("# router boot evidence, read-only capture at "
              + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)) + "\n")
    (d / name).write_text(header + r.stdout, encoding="utf-8")
    for old in sorted(d.glob("router-boot-*.log"))[:-BOOT_LOGS_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass
    return name, None


def measure(now=None):
    """One read-only router pass. Returns a row; never raises."""
    now = time.time() if now is None else now
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", REMOTE],
                           capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return _row(now, error=type(exc).__name__ + ": " + str(exc)[:120])
    if r.returncode != 0:
        return _row(now, error=f"ssh exit {r.returncode}: " + nb.stderr_summary(r.stderr))
    try:
        return _row(now, body=parse(r.stdout))
    except ValueError as exc:
        return _row(now, error="unreadable router output: " + str(exc)[:120])


def trim(rows, now):
    """Rows no older than KEEP_S."""
    return [row for row in rows if isinstance(row.get("ts"), (int, float)) and now - row["ts"] <= KEEP_S]


def main(argv=None):
    ap = argparse.ArgumentParser(description=nb.doc_summary(__doc__))
    ap.add_argument("--home", default=str(SITE))
    args = nb.parse_argv(ap, argv)
    path = Path(args.home) / "network" / LOG_NAME
    now = time.time()
    try:
        kept = trim(nb.decode_router_rows(path.read_text()), now)
    except OSError:
        kept = []
    reason = backoff_reason(kept, now)
    if reason:
        row = _row(now, error=reason)
        last = last_load_row(kept)
        if last is not None:
            row["last_load"] = last["router_load"]
            row["last_load_age_s"] = round(now - last.get("ts", now))
    else:
        row = measure(now)
        if row.get("ok") and boot_capture_needed(kept, row.get("uptime_s")):
            name, err = capture_boot(Path(args.home), now)
            if name:
                row["boot_log"] = name
            else:
                row["boot_log_error"] = err
    kept.append(row)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in kept))
    tmp.replace(path)
    print(json.dumps(row, sort_keys=True))
    return 0 if row["ok"] else 3  # 3 = UNKNOWN in the duty contract, not RED


if __name__ == "__main__":
    sys.exit(main())

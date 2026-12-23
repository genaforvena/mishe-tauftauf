#!/usr/bin/env python3
"""PaperVPN endpoint round trip for the network window: a bounded router eth0 ping per endpoint.

Read-only. One `ssh router` run reads the sing-box outbound server addresses and server_name from
/etc/sing-box/config.json (IP literals only), pings each with `ping -I eth0 -c 8 -W 3` so the
figure is the real WAN path and not sing-box answering via tun0, takes one bounded direct TLS
handshake per endpoint (`curl --interface eth0 --resolve server_name:443:ip`, one sample, 6 s cap),
and appends one row per endpoint to SITE/network/endpoint-rtt.jsonl in the shape the window's
PAPERVPN END line and WHERE TIME GOES clause read
({at, target, from, avg_ms, loss, packets, handshake_ms}; handshake_ms is null when the direct TLS
handshake did not complete). In the same ssh pass it also takes one bounded direct TLS handshake to
each ordinary host the tunnel probe uses (www.gstatic.com, www.cloudflare.com) and appends one row
per host to SITE/network/direct-handshake.jsonl ({at, host, from, handshake_ms}), so WHERE TIME
GOES prints a live outside-tunnel reference with its age instead of only the dated 90-200 ms range.
A failed read appends nothing, so the rows age to UNKNOWN in the window — never a calm old number.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import network_boundary as nb  # noqa: E402  - all router-output decoding lives in the boundary

SITE = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
LOG_NAME = "endpoint-rtt.jsonl"
DIRECT_LOG_NAME = "direct-handshake.jsonl"
PINGS = 8
TIMEOUT_S = 60
KEEP_S = 7 * 86400
FROM = "router eth0"
# The ordinary sites the tunnel probe already uses (rust/mishe-network-probe). Measuring the
# same hosts outside the tunnel gives WHERE TIME GOES a live direct reference beside the
# tunnelled handshake, so the dated 90-200 ms range is no longer printed as if it were today's.
DIRECT_HOSTS = ("www.gstatic.com", "www.cloudflare.com")

# The router reads its own sing-box config and pings those servers; nothing is
# changed there. Only IPv4 literals are pinged (hostnames like cloudflare-dns.com
# are DNS outbounds, not the proxy endpoint). ping's own summary carries the
# average and loss; at least one reply is required for a usable figure.
# The same pass then takes one bounded curl --interface eth0 handshake to each
# ordinary host, with no --resolve, going out the WAN as the router resolves it.
REMOTE = (
    "targets=$(grep -o '\"server\": *\"[^\"]*\"' /etc/sing-box/config.json 2>/dev/null "
    "| cut -d'\"' -f4 | grep -E '^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+$' | sort -u); "
    "[ -n \"$targets\" ] || exit 1; "
    "for t in $targets; do echo \"@@TARGET $t\"; "
    "nice -n 10 ping -I eth0 -c 8 -W 3 \"$t\" 2>&1; done; "
    "sni=$(grep -o '\"server_name\": *\"[^\"]*\"' /etc/sing-box/config.json 2>/dev/null "
    "| head -n 1 | cut -d'\"' -f4 | grep -E '^[A-Za-z0-9.-]+$'); "
    "if [ -n \"$sni\" ]; then for t in $targets; do echo \"@@HANDSHAKE $t\"; "
    "nice -n 10 curl --interface eth0 -s -o /dev/null "
    "-w 'appconnect=%{time_appconnect} code=%{http_code}\\n' --max-time 6 "
    "--resolve \"$sni:443:$t\" \"https://$sni/\" 2>&1; done; fi; "
    "for h in " + " ".join(DIRECT_HOSTS) + "; do echo \"@@DIRECT $h\"; "
    "nice -n 10 curl --interface eth0 -s -o /dev/null "
    "-w 'appconnect=%{time_appconnect} code=%{http_code}\\n' --max-time 6 "
    "\"https://$h/\" 2>&1; done; true"
)


def collect_snapshot(at, run=None):
    """One read-only router pass in a single ssh call: (endpoint_rows, direct_rows), or (None, None)."""
    run = subprocess.run if run is None else run
    try:
        r = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", REMOTE],
                capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None, None
    if r.returncode != 0:
        return None, None
    try:
        rows = nb.decode_endpoint_pings(r.stdout, PINGS)
    except ValueError:
        return None, None
    if not rows:
        return None, None
    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(at))
    handshake = nb.decode_endpoint_handshake(r.stdout)
    endpoint_rows = [{"at": stamp, "from": FROM, "handshake_ms": handshake.get(row["target"]), **row}
                     for row in rows]
    direct = nb.decode_direct_handshake(r.stdout)
    direct_rows = [{"at": stamp, "from": FROM, "host": host, "handshake_ms": ms}
                   for host, ms in sorted(direct.items())]
    return endpoint_rows, direct_rows


def collect(at, run=None):
    """One read-only router pass; endpoint rows (without the stamp) on success, None on any failure."""
    rows, _ = collect_snapshot(at, run)
    return rows


def _append_log(home, log_name, rows, now):
    """Append one run's rows to a log, dropping rows older than KEEP_S. Returns the kept rows."""
    path = Path(home) / "network" / log_name
    kept = []
    try:
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            try:
                ts = nb.utc_epoch(row["at"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if now - ts <= KEEP_S:
                kept.append(row)
    except OSError:
        pass
    kept.extend(rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x, sort_keys=True) + "\n" for x in kept))
    return kept


def append_rows(home, rows, now):
    """Append one run's endpoint rows, dropping rows older than KEEP_S. Returns the kept rows."""
    return _append_log(home, LOG_NAME, rows, now)


def append_direct_rows(home, rows, now):
    """Append one run's ordinary-host direct handshake rows, dropping rows older than KEEP_S."""
    return _append_log(home, DIRECT_LOG_NAME, rows, now)


def run(home, now=None):
    """Collect once and append; returns the rows written, [] when the read failed. Never raises."""
    now = time.time() if now is None else now
    rows, direct_rows = collect_snapshot(now)
    if rows is None:
        return []
    append_rows(home, rows, now)
    if direct_rows:
        append_direct_rows(home, direct_rows, now)
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=nb.doc_summary(__doc__))
    ap.add_argument("--home", default=str(SITE))
    args = nb.parse_argv(ap, argv)
    rows = run(Path(args.home))
    if rows:
        print(json.dumps(rows, sort_keys=True))
    else:
        print("network endpoint-rtt: router read failed; no rows written (UNKNOWN)", file=sys.stderr)
    return 0 if rows else 3  # 3 = UNKNOWN in the duty contract, not RED


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""PaperVPN endpoint round trip for the network window: a bounded router eth0 ping per endpoint.

Read-only. One `ssh router` run reads the sing-box outbound server addresses from
/etc/sing-box/config.json (IP literals only), pings each with `ping -I eth0 -c 8 -W 3` so the
figure is the real WAN path and not sing-box answering via tun0, and appends one row per
endpoint to SITE/network/endpoint-rtt.jsonl in the shape the window's PAPERVPN END line reads
({at, target, from, avg_ms, loss, packets}). A failed read appends nothing, so the row ages to
UNKNOWN in the window — never a calm old number.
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
PINGS = 8
TIMEOUT_S = 60
KEEP_S = 7 * 86400
FROM = "router eth0"

# The router reads its own sing-box config and pings those servers; nothing is
# changed there. Only IPv4 literals are pinged (hostnames like cloudflare-dns.com
# are DNS outbounds, not the proxy endpoint). ping's own summary carries the
# average and loss; at least one reply is required for a usable figure.
REMOTE = (
    "targets=$(grep -o '\"server\": *\"[^\"]*\"' /etc/sing-box/config.json 2>/dev/null "
    "| cut -d'\"' -f4 | grep -E '^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+$' | sort -u); "
    "[ -n \"$targets\" ] || exit 1; "
    "for t in $targets; do echo \"@@TARGET $t\"; "
    "nice -n 10 ping -I eth0 -c 8 -W 3 \"$t\" 2>&1; done"
)


def collect(at, run=subprocess.run):
    """One read-only router pass; rows (without the stamp) on success, None on any failure. Never raises."""
    try:
        r = run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "router", REMOTE],
                capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        rows = nb.decode_endpoint_pings(r.stdout, PINGS)
    except ValueError:
        return None
    if not rows:
        return None
    stamp = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(at))
    return [{"at": stamp, "from": FROM, **row} for row in rows]


def append_rows(home, rows, now):
    """Append one run's rows, dropping rows older than KEEP_S. Returns the kept rows."""
    path = Path(home) / "network" / LOG_NAME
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


def run(home, now=None):
    """Collect once and append; returns the rows written, [] when the read failed. Never raises."""
    now = time.time() if now is None else now
    rows = collect(now)
    if rows is None:
        return []
    append_rows(home, rows, now)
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

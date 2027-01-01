#!/usr/bin/env python3
"""Per-device reachability for the network window: a few pings to each named household device.

The gateway and internet probe cannot see one slow device, so this reading pings the household's
own named devices on the LAN (a fixed short list) and appends one row per run to
SITE/network/devices.jsonl. A failed ping is recorded as failed, never as a pass, so a dead probe
shows as UNKNOWN in the detector, not as a calm house.

Bounded: a few ICMP echoes per device with a short per-run timeout, no scanning, no content.
Privacy: the row carries the household's device name and derived numbers only, no addresses.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

from concurrent.futures import ThreadPoolExecutor
import network_boundary as nb  # noqa: E402  - all text decoding lives in the boundary
import network_router  # noqa: E402  - client_id: the router's short hash of a MAC, the same id it writes

SITE = Path(os.environ.get("MISHE_TAUFTAUF_HOME") or os.environ.get("MISHE_SEED_HOME") or ".mishe-tauftauf")
LOG_NAME = "devices.jsonl"
PINGS = 5
PING_TIMEOUT_S = 25
# Keep every complete UTC day device_sleep_pattern can read in its lookback, plus today:
# the sleep phrase learns the usual awake hours from up to SLEEP_LOOKBACK_DAYS complete UTC
# days before today, so the old 2-day log had already pruned the history to one complete day
# (live iMac-Rozalia 2026-12-21: the "looks asleep / past its usual wake hour" phrase vanished).
KEEP_S = (nb.SLEEP_LOOKBACK_DAYS + 1) * 86400

# Two ping shapes per device, because one shape on this LAN reads wrong.
#
# BURST_PINGS echoes arrive back to back (one second apart, ping's default), which is a shape a
# device that answers in ~1 ms still fails: measured on 2026-11-30, 5 of 60 default-interval echoes
# exceeded 100 ms, so a 5-echo burst hitting one of them reports "123 ms avg" on a sub-millisecond
# link. The same device measured with 0.25 s spacing gives a median of 0.9 ms over 200 echoes.
#
# STEADY_PINGS echoes arrive STEADY_INTERVAL_S apart, far beyond one round trip, so its average is
# the link the device actually lives on. The burst stays as the loss check: a burst still catches a
# device that answers some echoes and drops others, which the steady pass would smooth out.
#
# BURST_PINGS is 20, not 5 (2026-12-15): a 5-echo burst on a genuinely lossy link reads "100% loss,
# no reply" whenever all five echoes land in a drop spell — iPad-Rozalia at 40–75% spaced loss had
# burst ok=False in 56 of the last 60 runs while its spaced pass answered every time, and three
# bursts sent seconds apart read 100%, 0%, 0% loss. The no-reply verdict was a small-sample coin
# flip, not the device. At 20 echoes a silent burst means the device dropped twenty echoes in a
# row, which is real evidence; a partial burst reports its loss% and stays a usable reading.
BURST_PINGS = 20
STEADY_PINGS = 40
STEADY_INTERVAL_S = 0.25
PING_INTERVAL_TIMEOUT_S = 25      # bound on the steady pass alone; ping's own -w stops it early
BURST_TIMEOUT_S = 30              # 20 echoes at ping's default 1 s spacing plus the reply tail
# A device can be alive and still drop almost every ICMP echo: iPad-Rozalia answers ARP and
# refuses a TCP connect in under 0.1 s while dropping 81% of 60 spaced echoes (paired with the
# iMac at 0% the same minute, 2026-12-15). A ping-only probe would call that device dead. So when
# both ping passes got no reply, one bounded TCP connect to a closed port decides: a refusal is a
# real answer from the device's own stack, a timeout is not evidence either way.
TCP_FALLBACK_PORT = 9
TCP_FALLBACK_TIMEOUT_S = 2.0

# name the household recognises -> LAN address and MAC. Addresses and MACs stay in this file, never in the rows.
# The MAC is matched through the router's client id (a hash), so a renamed device still reads ASSOCIATED.
# The other six Wi-Fi clients are deliberately absent: iPhone and WIN-Q6GL9FIR3QI do not answer
# ICMP (smoke 2026-12-14: associated on strong signal, total loss at spaced 0.25 s too), so pinging
# them would report a permanent silence that says nothing about their link; DZHAMALOVA-R-01 and
# tv8cd9ff85f1ea are occasional guests whose leases came and went. The WI-FI line still names all
# seven clients with signal and band. iPad-Rozalia, Redmi-10 and android-c8555260fe2d8f99 answered
# the spaced pass the same morning (smoke 2026-12-14, 20 echoes: ~49/~91/~46 ms avg, 0% loss), so
# their ping numbers are a reading a person can act on. mesh-home is this host itself.
#
# The iPad's identity is not stable: iOS uses a private Wi-Fi address (2A:D9:79:… is locally
# administered) and the DHCP lease can hand it another address. On 2026-12-15 it moved from
# 192.168.8.201 / 6C:4A:85:D4:CA:1E to 192.168.8.235 / 2A:D9:79:2A:70:D3, and on 2026-12-21 the
# router's lease and assoclist both had it back at 192.168.8.201 / 6C:4A:85:D4:CA:1E: the old
# entry answered nothing for 24 h while the device was associated and answering at .201 (three
# pings 2.5-2.8 ms after the first echo). On 2026-12-22 22:03Z it rotated to .235 / 2A:D9:79:2A:70:D3
# again and stayed there; the stored .201 entry then read "off the Wi-Fi" while the router listed
# the iPad assoclist at -28 dBm on 2.4 GHz (lease .235 2A:D9:79:2A:70:D3 "iPad", 2026-12-24 15:34Z).
# Re-read it with
# `ssh router 'cat /tmp/dhcp.leases; iwinfo ra0 assoclist'` when it reads ABSENT
# for long: a rotated identity looks exactly like a device that left.
DEVICES = (
    ("iMac-Rozalia", "192.168.8.214", "7C:C3:A1:A5:20:D7"),
    ("iPad-Rozalia", "192.168.8.235", "2A:D9:79:2A:70:D3"),
    ("Redmi-10", "192.168.8.203", "CA:DC:F3:77:04:53"),
    ("android-c8555260fe2d8f99", "192.168.8.184", "D0:22:BE:BB:98:DF"),
)

# Other (address, MAC) pairs a device has held. The probe pings the first candidate the kernel's
# neighbour table holds live, so a rotation is followed without an edit. 2027-01-01 17:23Z: the
# iPad's lease and ARP were back at .201 / 6C:4A:85:D4:CA:1E (ping 2/2 answered) while the probe
# kept pinging the stale .235 entry, which read FAILED and made the row UNKNOWN for hours.
DEVICE_ALTERNATES = {
    "iPad-Rozalia": (("192.168.8.201", "6C:4A:85:D4:CA:1E"),),
}
LIVE_NEIGHBOUR_STATES = ("REACHABLE", "STALE", "DELAY", "PROBE")


def live_address(name, address, mac, lease_ip=None):
    """The (address, MAC) this device is on right now: the first candidate the neighbour table holds, else the listed one.

    The router's lease for the device's hostname comes first when the newest router read has it
    (the lease follows a rotated private MAC, which a fixed list cannot). A candidate the table
    does not hold (FAILED, UNKNOWN or absent) is skipped, so a device that has left every address
    keeps its listed address and its silence still reads as silence.
    """
    candidates = [(address, mac), *DEVICE_ALTERNATES.get(name, ())]
    if lease_ip:
        candidates.insert(0, (lease_ip, mac if lease_ip == address else None))
    for cand_address, cand_mac in candidates:
        if neighbour_state(cand_address) in LIVE_NEIGHBOUR_STATES:
            return cand_address, cand_mac
    return address, mac


def ping(address, pings=BURST_PINGS, interval=None, timeout=BURST_TIMEOUT_S):
    """Run a few pings to one device; a failure to run is a failed row, never a pass.

    Sent from an unprivileged ICMP socket in this process rather than the iputils ping binary:
    ping calls setuid() (even as the same uid) which marks it non-dumpable, and the fail-closed
    drift-across-sites probe then sees the producer unit as unreadable while a ping child lives.
    ``timeout`` stays in the signature for existing callers; the probe's own deadline bounds it.
    """
    return nb.icmp_echo(address, pings, 1.0 if interval is None else interval)


def neighbour_state(address, run=subprocess.run):
    """The kernel's IPv4 neighbour state for one device: REACHABLE/STALE/DELAY/PROBE, FAILED, or UNKNOWN.

    FAILED means the LAN address did not answer ARP at all, which separates a device that has
    left the Wi-Fi from one that is associated but silent to pings. An unreadable table is UNKNOWN.
    """
    try:
        out = run(["ip", "-4", "neigh", "show", address], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return "UNKNOWN"
    if out.returncode != 0:
        return "UNKNOWN"
    return nb.decode_neighbour(out.stdout)


def tcp_alive(address, port=TCP_FALLBACK_PORT, timeout=TCP_FALLBACK_TIMEOUT_S):
    """Whether the device's IP stack answered a TCP connect: True on a refusal (a real RST), False otherwise.

    Only asked when no ping echo came back, so a reply here means the device is reachable and
    only its ICMP is quiet, never that the link is healthy: a timeout, an unreachable error or a
    failed syscall all return False and leave the row's silence as it was.
    """

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((address, port))
        return True  # an open port answers too: the stack is there
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    finally:
        sock.close()


ROUTER_STALE_S = 15 * 60  # same bound as network_view.STALE_ROUTER_S: three missed producer runs


def _plain(name):
    """Case, spaces and punctuation removed: the router's hostname may differ in case from the device name."""
    return "".join(ch for ch in str(name).lower() if ch.isalnum())


def _matches_client(client, name, want_id):
    """Whether a router client row is this device: by MAC id, exact name, or the name's first word.

    iOS presents its private MAC in the DHCP lease as a shorter hostname: the lease says "iPad"
    while the household label is "iPad-Rozalia". When the iPad rotates its private address
    (2026-12-15, 12-21, 12-22) the client id changes, and matching only by id or exact name made
    the probe read "left Wi-Fi" for an associated device. Matching the first word of the label
    ("iPad" in "iPad-Rozalia") keeps the association visible across a MAC rotation.
    """
    if not isinstance(client, dict):
        return False
    if want_id and client.get("id") == want_id:
        return True
    cname = _plain(client.get("name"))
    if not cname:
        return False
    dname = _plain(name)
    if cname == dname:
        return True
    raw = str(name).lower()
    i = 0
    while i < len(raw) and not raw[i].isalnum():
        i += 1
    j = i
    while j < len(raw) and raw[j].isalnum():
        j += 1
    return len(cname) >= 3 and i < j and _plain(raw[i:j]) == cname


def _fresh(ts, now):
    """Whether a router read is fresh enough to explain a device: not older than ROUTER_STALE_S.

    A read a few seconds ahead of this process's clock is still the newest truth: the producer
    stamps its row when its ssh read finishes, and a run that started just before another
    process's `now` can land ahead of it by the router's own reply latency. Live 2026-12-15
    13:11Z every device read wifi UNKNOWN for one run because of that skew, and one run later
    the same log listed all four. Only a read far in the future (more than the same bound) is
    not trusted, since then the clock, not the read, is the thing that is wrong.
    """
    age = now - ts
    return -ROUTER_STALE_S <= age <= ROUTER_STALE_S


def wifi_state(home, name, mac=None, now=None):
    """Whether the router's newest successful read lists the device as a Wi-Fi client: ASSOCIATED, ABSENT, or UNKNOWN.

    A client matches by its MAC's id (when the device's MAC is known) or by its hostname.

    Read from SITE/network/router.jsonl only (no extra SSH). Only a fresh, successful router read counts:
    a stopped router producer must not explain a silent device with hours-old data. A poll the router
    skipped for its own load limit writes ok=False and lists no clients; deciding from that row would
    hide a device the poll just before it listed, so the newest successful read decides and the
    freshness bound is checked against that read's ts. A device associated to Wi-Fi but silent to ARP
    and ping is asleep or its IP stack is suspended; a device absent from Wi-Fi has left.
    """
    now = time.time() if now is None else now
    rows = nb.decode_router_rows(_read_text(home / "network" / "router.jsonl"))
    if not rows:
        return "UNKNOWN"
    last = next((r for r in reversed(rows) if r.get("ok")), None)
    if last is None or not _fresh(last["ts"], now):
        return "UNKNOWN"
    if not isinstance(last.get("clients"), list):
        return "UNKNOWN"
    want_id = network_router.client_id(mac) if mac else None
    for c in last["clients"]:
        if _matches_client(c, name, want_id):
            return "ASSOCIATED"
    return "ABSENT"


def radio_place(home, name, mac=None, now=None):
    """The band and signal the router's newest successful read gives this device: "2.4 GHz -24 dBm", or UNKNOWN.

    The same read wifi_state uses, so the two never disagree. Signal alone does not explain loss (the
    iPad sat at -24 dBm while dropping most echoes), but band does: a device alone on 5 GHz and one
    sharing 2.4 GHz with the house are different stories, and without the band the window cannot say
    which. Derived numbers only, the router's own names.
    """
    now = time.time() if now is None else now
    rows = nb.decode_router_rows(_read_text(home / "network" / "router.jsonl"))
    if not rows:
        return "UNKNOWN"
    last = next((r for r in reversed(rows) if r.get("ok")), None)
    if last is None or not _fresh(last["ts"], now):
        return "UNKNOWN"
    clients = last.get("clients")
    if not isinstance(clients, list):
        return "UNKNOWN"
    want = network_router.client_id(mac) if mac else None
    for c in clients:
        if not isinstance(c, dict):
            continue
        if _matches_client(c, name, want):
            band, dbm = c.get("band"), c.get("dbm")
            if band and isinstance(dbm, int):
                return f"{band} GHz {dbm} dBm"
            return "UNKNOWN"
    return "ABSENT"


def _read_text(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


def _read_rows(path):
    try:
        text = Path(path).read_text()
    except OSError:
        return []
    return nb.decode_json_lines(text)


def prune_rows(rows, now, keep_s=KEEP_S):
    """Rows within the retention span; a row without a numeric timestamp is dropped."""
    return [r for r in rows if isinstance(r, dict)
            and isinstance(r.get("ts"), (int, float)) and now - r["ts"] <= keep_s]


# The whole per-device pass is bounded so one silent device cannot stretch a run past the duty
# timeout (60 s): devices are pinged in parallel threads (each thread waits on its own subprocess,
# so the spaced echoes of different devices overlap instead of adding up), and a device still
# running at the deadline is recorded as a failed ping, never dropped, so the silence stays visible.
RUN_DEADLINE_S = 45


def lease_address(home, name, now=None):
    """The address the router's newest successful read leases to this device by hostname, or None.

    Same freshness rule as wifi_state: a stale or failed router read gives no lease, so the
    listed and alternate addresses decide as before.
    """
    now = time.time() if now is None else now
    rows = nb.decode_router_rows(_read_text(home / "network" / "router.jsonl"))
    last = next((r for r in reversed(rows) if r.get("ok")), None)
    if last is None or not _fresh(last["ts"], now):
        return None
    for lease in last.get("leases") or []:
        if isinstance(lease, dict) and lease.get("ip") and _matches_client({"name": lease.get("host")}, name, None):
            return lease["ip"]
    return None


def _probe_device(home, name, address, mac, now):
    address, mac = live_address(name, address, mac, lease_address(home, name, now))
    # The back-to-back burst first: it is the loss check and the fast verdict on a silent link.
    result = ping(address, BURST_PINGS)
    # Then the spaced pass. Its keys are prefixed so both shapes live in one row and no reader
    # can silently take the spaced average for the burst's.
    steady = ping(address, STEADY_PINGS, STEADY_INTERVAL_S, PING_INTERVAL_TIMEOUT_S)
    # Store the spaced pass under its own prefixed keys: the burst's ok/loss_pct/avg_ms above are
    # the loss check's answer and must never be rewritten by the spaced pass's reply.
    result.update(nb.device_ping_steady_fields(steady))
    # Both passes silent: one bounded TCP connect tells a dead device from one that only drops
    # ICMP. Only stored when it answered, so an ordinary timeout costs the row nothing and the
    # ping's silence stays the verdict either way.
    if not nb.device_ping_answered(result) and tcp_alive(address):
        result["tcp_alive"] = True
    result["neigh"] = neighbour_state(address)
    result["wifi"] = wifi_state(home, name, mac, now=now)
    # The band and signal behind that association: the one fact that says whether a lossy device
    # is alone on its radio or sharing the crowded 2.4 GHz one. Same router read, no extra SSH.
    result["radio"] = radio_place(home, name, mac, now=now)
    return result


def run(home, now=None):
    now = time.time() if now is None else now
    # The deadline is measured on the monotonic clock from this point.  It used
    # to be RUN_DEADLINE_S - (time.time() - now), mixing the real clock with
    # the caller's ``now``: with a supplied clock hours old the timeout was
    # clamped to 0 and healthy probes were recorded as timeouts (2026-12-19).
    started = time.monotonic()
    result = {}
    pool = ThreadPoolExecutor(max_workers=len(DEVICES))
    try:
        futures = {name: pool.submit(_probe_device, home, name, address, mac, now)
                   for name, address, mac in DEVICES}
        for name, future in futures.items():
            try:
                result[name] = future.result(
                    timeout=max(0.0, RUN_DEADLINE_S - (time.monotonic() - started)))
            except Exception as exc:  # a probe that cannot finish in the deadline is a failed row, never a missing one
                result[name] = {"ok": False, "why": f"ping did not finish: {type(exc).__name__}"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    row = {
        "ts": now,
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "devices": result,
    }
    path = home / "network" / LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    kept = prune_rows(_read_rows(path), now)
    kept.append(row)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in kept))
    os.replace(tmp, path)
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", type=Path, default=SITE)
    a = nb.parse_argv(ap, None)
    row = run(a.home)
    failed = [name for name, res in row["devices"].items() if not res.get("ok")]
    print(f"network-devices: {len(row['devices']) - len(failed)}/{len(row['devices'])} answered"
          + (f"; no reply from {', '.join(failed)}" if failed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())

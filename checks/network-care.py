#!/usr/bin/env python3
"""Detectors for the network window, router readings and the network mind's improvement.

  window    the outer tmux window "network" exists and its pane runs tools/network_view.py
  progress  the network mind's wall is fresh and network files were committed recently
  uplink    the WAN receive-drop rate (eth0 rx_dropped) from router readings stays under the bound
  vpn       sing-box is running and tun0 is up in the newest router reading
  wifi      the read-only iwinfo channel/noise and frame-loss sub-readings are present and plausible
  wifi-quality  a band's failed-transmit share stays much worse than usual for two completed hours
  load      the router's own load/free-RAM self-limit is not breached for long
  devices   the named household devices answer their own pings (network/devices.jsonl)
  probe     the newest network-probe row is fresh and carries the 0.2.0 host block (cpu/io pressure)
  endpoint the newest router eth0 round trip per PaperVPN endpoint (network/endpoint-rtt.jsonl) is fresh

Exit: 0 GREEN, 2 RED (the window is missing/wrong, or the mind has gone quiet), 3 UNKNOWN
(tmux or git cannot be read).  Nothing here holds a signal GREEN by hand.
"""
import argparse
import calendar
import ipaddress
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import network_boundary as nb

WALL_MAX_AGE_S = 6 * 3600
COMMIT_MAX_AGE_S = 48 * 3600
FILES = ("tools/network_view.py", "tools/network_boundary.py", "rust/mishe-network-probe", "checks/network-care.py")


RESPAWN = ("tmux respawn-pane -k -c {repo} -t {session}:network "
           "'env MISHE_TAUFTAUF_HOME=$MISHE_SEED_HOME python3 tools/network_view.py'")
WINDOW_FILES = ("tools/network_view.py", "tools/network_boundary.py")
WINDOW_ERROR_MARKER = "WINDOW ERROR"  # the view's own error frame, printed by network_view.render_frame()


RELOAD_GRACE_S = 30        # the view checks its own files every 10 s; a younger edit has not had a redraw


def window_copy_stale(home, repo):
    """0 when the view's running copy is the code on disk now, 2 when it differs (a copy from before the
    last change, which the view itself should have reloaded) or it never reported its copy, 3 when the
    files cannot be read.  Compared by content, so a commit of unchanged code is not a false RED.  A
    difference within RELOAD_GRACE_S of the newest file write is GREEN: the view reloads on its next
    redraw, and an edit that races the five-minute check is not a stale window yet.

    The tree compared is the one the copy reported it came from: a pane started from a site release
    follows the pin (tools/network_view.py reload_files), so it is judged on the pin's files, and a
    release older than the pin is RED at once even when that release's own bytes are unchanged.  A
    checkout pane, or one from before the root was recorded, is judged on the checkout."""
    try:
        state = json.loads((home / "network" / "window.json").read_text())
        running = str(state["fingerprint"])
    except (OSError, ValueError, KeyError, TypeError):
        print("network-care: the view has not reported its running copy (window.json missing or pre-fingerprint)",
              file=sys.stderr)
        return 2
    try:
        tree = Path(state.get("root") or repo).resolve()
        releases = (home / "releases").resolve()
    except (OSError, RuntimeError, TypeError):
        print("network-care: the view's tree is unreadable; cannot tell", file=sys.stderr)
        return 3
    if tree.parent == releases:
        # Only a release-loaded pane follows the pin; a checkout pane watches its own files.
        try:
            pin = (home / "runtime" / "current").resolve(strict=True)
        except (OSError, RuntimeError):
            print("network-care: the pin is unreadable; cannot tell", file=sys.stderr)
            return 3
        if tree != pin:
            # The pane checks the pin once per redraw (10 s), so a pin that moved just now is a pane about
            # to heal, not a stale window; the same grace covers a restore that races the pin.
            try:
                pin_age = time.time() - (home / "runtime" / "current").lstat().st_mtime
            except OSError:
                pin_age = None
            if pin_age is not None and 0 <= pin_age < RELOAD_GRACE_S:
                return 0
            loaded = float(state.get("loaded", state.get("started", 0)))
            print(f"network-care: the window runs a copy from release {tree.name}, which is not the pin "
                  f"{pin.name} (copy loaded {time.strftime('%H:%M:%SZ', time.gmtime(loaded))}); "
                  "a release pane follows the pin itself, so this one cannot", file=sys.stderr)
            return 2
    try:
        disk = hashlib.sha256()
        written = 0.0
        for rel in WINDOW_FILES:
            path = tree / rel
            written = max(written, path.stat().st_mtime)
            disk.update(path.read_bytes())
    except OSError as exc:
        print(f"network-care: view files unreadable in {tree}: {exc}", file=sys.stderr)
        return 3
    if running != disk.hexdigest():
        since_write = time.time() - written
        if 0 <= since_write < RELOAD_GRACE_S:
            return 0
        # the running copy's own load time, not the process start time: an os.execv reload keeps the pid
        loaded = float(state.get("loaded", state.get("started", 0)))
        print(f"network-care: the window runs a copy of the view that differs from the files on disk in {tree} "
              f"(copy loaded {time.strftime('%H:%M:%SZ', time.gmtime(loaded))}, "
              f"code changed {since_write:.0f}s ago)",
              file=sys.stderr)
        return 2
    return 0


START_SLACK_S = 5          # clock-tick rounding between process start and the view's own timestamp
MAX_START_LAG_S = 600      # the view stamps "started" during its own startup, well within this


def process_argv(pid):
    """The argument vector of the live process with this pid, as a list (None when unreadable)."""
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return [a.decode(errors="replace") for a in raw.split(b"\0") if a]


def is_view_argv(argv):
    """True only when the process is an interpreter running tools/network_view.py as its script: the
    first argument that is not an interpreter option must be the script itself, not -c/-m code, and a
    script merely mentioning network_view.py later in argv does not count."""
    if not argv or not Path(argv[0]).name.startswith("python"):
        return False
    for arg in argv[1:]:
        if arg in ("-c", "-m"):
            return False
        if arg.startswith("-"):
            continue
        return Path(arg).name == "network_view.py"
    return False


def window_process(home, pane_pid, pane_cmd):
    """0 when the process running in the pane right now is the recorded view, 2 when it is not (a pane
    that was respawned, a process other than the view, a window state that names another pid, or a
    pid that was reused after the view started), 3 when the process cannot be read.  pane_start_command
    alone is not enough: it names what the pane was started with, not what runs in it now."""
    if not pane_pid.isdigit():
        print("network-care: tmux did not report the pane's process; cannot tell", file=sys.stderr)
        return 3
    argv = process_argv(pane_pid)
    if argv is None:
        print(f"network-care: pane process {pane_pid} is not readable; cannot tell", file=sys.stderr)
        return 3
    if not is_view_argv(argv):
        print(f"network-care: pane process {pane_pid} runs {' '.join(argv)!r}, not the network view", file=sys.stderr)
        return 2
    try:
        state = json.loads((home / "network" / "window.json").read_text())
        recorded = str(state["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0  # no state yet: window_copy_stale reports that case
    if recorded != pane_pid:
        print(f"network-care: the pane runs pid {pane_pid} but the view recorded pid {recorded} "
              "(its fingerprint describes another process)", file=sys.stderr)
        return 2
    started = nb.process_start(pane_pid)
    try:
        recorded_start = float(state["started"])
    except (KeyError, ValueError, TypeError):
        print("network-care: the view recorded no start time; cannot tell whether its pid was reused", file=sys.stderr)
        return 3
    if started is None:
        print(f"network-care: pane process {pane_pid} start time is not readable; cannot tell", file=sys.stderr)
        return 3
    lag = recorded_start - started
    if not (-START_SLACK_S <= lag <= MAX_START_LAG_S):
        print(f"network-care: pid {pane_pid} started {lag:+.0f}s from the view's recorded start; "
              "the pid was reused or the state is stale", file=sys.stderr)
        return 2
    return 0


def window_frame_health(session):
    """0 for a normal frame, 2 when the visible pane says WINDOW ERROR, 3 when its text cannot be read.

    The view's error frame declares that nothing in the pane is a reading, but the process is still
    alive and runs the current code, so the identity and copy-freshness checks alone call it GREEN.
    Only the visible pane is captured, not scrollback: a past error that has scrolled off must not
    hold a recovered window RED. An unreadable or empty pane is UNKNOWN, never a pass.
    """
    try:
        r = subprocess.run(["tmux", "capture-pane", "-p", "-t", f"{session}:network"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"network-care: pane text unreadable: {exc}", file=sys.stderr)
        return 3
    if r.returncode != 0 or not r.stdout.strip():
        print("network-care: pane text unreadable; cannot tell", file=sys.stderr)
        return 3
    if WINDOW_ERROR_MARKER in r.stdout:
        print("network-care: pane shows WINDOW ERROR; nothing in it is a reading", file=sys.stderr)
        return 2
    return 0


def window(session, home, repo):
    try:
        r = subprocess.run(["tmux", "list-panes", "-t", f"{session}:network", "-F",
                            "#{pane_dead} #{pane_pid} #{pane_start_command}"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"network-care: tmux unreadable: {exc}", file=sys.stderr)
        return 3
    if r.returncode != 0:
        if "no server" in r.stderr or "error connecting" in r.stderr:
            print("network-care: tmux server unreachable; cannot tell", file=sys.stderr)
            return 3
        print(f"network-care: no window {session}:network", file=sys.stderr)
        return 2
    fields = r.stdout.split(maxsplit=2)
    if len(fields) < 3 or "network_view.py" not in fields[2] or fields[0] != "0":
        print("network-care: window exists but is dead or not running network_view.py", file=sys.stderr)
        return 2
    identity = window_process(home, fields[1], fields[2])
    if identity != 0:
        return identity
    stale = window_copy_stale(home, repo)
    if stale == 2:
        print("network-care: respawn it with: " + RESPAWN.format(session=session, repo=repo.resolve()), file=sys.stderr)
        return 2
    if stale == 3:
        return 3
    frame = window_frame_health(session)
    if frame != 0:
        return frame
    print("network-care: window GREEN")
    return 0


def progress(home, repo):
    wall = home / "walls" / "network.md"
    try:
        age = time.time() - wall.stat().st_mtime
    except OSError:
        print("network-care: the network mind has no wall yet", file=sys.stderr)
        return 2
    if age > WALL_MAX_AGE_S:
        print(f"network-care: wall is {age / 3600:.1f}h old (bound {WALL_MAX_AGE_S // 3600}h)", file=sys.stderr)
        return 2
    try:
        r = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%ct", "--", *FILES],
                           capture_output=True, text=True, timeout=30)
        stamp = r.stdout.strip()
        if r.returncode != 0 or not stamp.isdigit():
            raise ValueError(r.stderr)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"network-care: git history unreadable: {exc}", file=sys.stderr)
        return 3
    since = time.time() - int(stamp)
    if since > COMMIT_MAX_AGE_S:
        print(f"network-care: no network improvement committed for {since / 3600:.0f}h", file=sys.stderr)
        return 2
    print(f"network-care: progress GREEN wall_age={age:.0f}s last_commit={since / 3600:.1f}h ago")
    return 0


UPLINK_WINDOW_S = 2 * 3600     # the rate is judged over the last two hours of router readings
UPLINK_MIN_SPAN_S = 1.8 * 3600  # a RED rate needs the readings to actually cover that span
UPLINK_MAX_AGE_S = 900         # the newest router reading must be this fresh, else UNKNOWN
UPLINK_RED_PER_HOUR = 400      # rx_dropped per hour above this for the full span is RED
WAN_FLAP_RED = 3               # carrier drops inside the window that mean a cable or port fault


GATE_SKIP_MARKS = ("mishe-producer-network-", "unmet condition check", "mishe-containment/tripped")


def gate_skips_between(last_ts, now):
    """Count network producers the systemd condition gate skipped in (last_ts, now], from the user
    journal.  A skip line is the trip gate's own evidence (ConditionPathExists on the containment latch),
    unlike the containment pressure samples, which fall in most quiet windows too.  Returns None when the
    journal cannot be read, so the caller keeps the plain age message."""
    try:
        r = subprocess.run(["journalctl", "--user", "--no-pager", "-o", "cat",
                            "--since", f"@{int(last_ts)}", "--until", f"@{int(now) + 1}"],
                           capture_output=True, text=True, errors="replace", timeout=15)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if r.returncode != 0:
        return None
    return sum(1 for line in r.stdout.splitlines() if all(mark in line for mark in GATE_SKIP_MARKS))


def stale_message(what, last_ts, now):
    """The UNKNOWN text for a reading that is too old.  When the journal shows network producers skipped
    by their condition gate in the same gap, the text says the gap is a trip skip, not a calm network.
    It stays UNKNOWN, never GREEN."""
    base = f"network-care: newest {what} reading is {(now - last_ts) / 60:.0f} min old"
    skips = gate_skips_between(last_ts, now)
    if skips is None:
        return base
    if skips:
        return (base + f"; {skips} network producer run(s) were skipped by their containment condition in "
                "that gap (a trip, not a dead probe; still UNKNOWN until the next run)")
    return base + "; no producer was skipped by a condition in that gap, so check the producer itself"


def uplink_state(rows, now):
    """Judge the WAN receive-drop rate and the physical link from router readings (dicts with 'ts',
    'uplink' and 'wan_link').

    Returns (code, message): 0 GREEN, 2 RED, 3 UNKNOWN.  A dead or stale probe is UNKNOWN, never GREEN.
    Both counters are cumulative since the router booted and restart with it (or a driver reset), so
    each is summed step by step and any step backwards is a restart: the values seen on either side
    still count as a lower bound, three or more link drops stay RED, and a restarted window below
    that is UNKNOWN — a reboot can neither look like a flapping cable nor hide one."""
    fresh = []
    for row in rows:
        try:
            ts = float(row["ts"])
            up = row["uplink"]
            dropped = int(up["rx_dropped"])
            errors = int(up["rx_errors"])
        except (KeyError, TypeError, ValueError):
            continue
        if now - ts <= UPLINK_WINDOW_S and ts <= now + START_SLACK_S:
            link = row.get("wan_link")
            fresh.append((ts, dropped, errors, link if isinstance(link, dict) else None))
    if not fresh:
        return 3, "network-care: no router uplink reading in the last two hours"
    fresh.sort()
    last_ts, _, last_err, last_link = fresh[-1]
    if now - last_ts > UPLINK_MAX_AGE_S:
        return 3, stale_message("router uplink", last_ts, now)
    if last_err > 0:
        return 2, f"network-care: eth0 has {last_err} receive errors (a link fault, not drops)"
    if not last_link or last_link.get("speed_mbps") is None:
        return 3, "network-care: the newest router read has no physical WAN link state (speed/drops)"
    if len(fresh) < 2:
        return 3, "network-care: only one router uplink reading; no rate yet"
    first_ts = fresh[0][0]
    span = last_ts - first_ts
    if span <= 0:
        return 3, "network-care: router uplink readings do not span a time; no rate"
    duplex = last_link.get("duplex")
    link_txt = f"{last_link['device']} {last_link['speed_mbps']} Mb/s" + (
        f" {duplex} duplex" if duplex in ("full", "half") else "")
    dropped, drops_restarted = nb.counter_steps([drop for _, drop, _, _ in fresh])
    per_hour = dropped * 3600.0 / span
    text = f"rx_dropped {per_hour:.0f}/h over {span / 3600:.1f} h"
    carriers = [(ts, link["carrier_down"]) for ts, _, _, link in fresh
                if link and isinstance(link.get("carrier_down"), int)]
    flaps = None
    carrier_restarted = False
    if len(carriers) >= 2:
        flaps, carrier_restarted = nb.counter_steps([count for _, count in carriers])
    if flaps is not None and flaps >= WAN_FLAP_RED:
        return 2, (f"network-care: the WAN link went down {flaps} times over {span / 3600:.1f} h "
                   f"({link_txt}; a cable or port fault)")
    if per_hour > UPLINK_RED_PER_HOUR and span >= UPLINK_MIN_SPAN_S:
        return 2, f"network-care: {text}, above {UPLINK_RED_PER_HOUR}/h for the full span"
    if drops_restarted or carrier_restarted:
        since = text + (f", {flaps} link drops" if flaps else "")
        return 3, ("network-care: a WAN counter restarted inside the window (router reboot or driver "
                   f"reset); counted since the restart: {since}; earlier window unknown")
    flap_txt = f", link down {flaps} times in the window" if flaps else ""
    return 0, f"network-care: uplink GREEN ({text}; {link_txt}{flap_txt})"


def router_readings(home, name="router.jsonl"):
    """The tail of a network JSONL log (router.jsonl by default) as decoded rows, or None when unreadable."""
    path = home / "network" / name
    rows = []
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 256 * 1024))
            tail = fh.read().decode("utf-8", "replace").splitlines()
        if size > 256 * 1024:
            tail = tail[1:]  # the first line may be cut mid-row
        for line in tail:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError as exc:
        print(f"network-care: router readings unreadable: {exc}", file=sys.stderr)
        return None
    return rows


def uplink(home):
    rows = router_readings(home)
    if rows is None:
        return 3
    code, message = uplink_state(rows, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


VPN_MAX_AGE_S = 900         # the newest VPN reading must be this fresh, else UNKNOWN
VPN_WINDOW_S = 30 * 60      # only readings from this window count


def vpn_state(rows, now):
    """Judge sing-box and tun0 from the newest fresh router VPN reading.

    Row shape: {"ts", "ok", "vpn": {"ps_ok", "sing_box", "tun0", "tun0_rx_bytes", "tun0_tx_bytes"}}.
    Returns (code, message): 0 GREEN, 2 RED, 3 UNKNOWN. A missing/stale reading, an unreadable process
    list, an unknown process/link or absent tunnel counters is UNKNOWN, never GREEN; a readable
    "sing-box NOT running" or a tun0 down/absent is RED. Like the window's VPN line, this judges the
    single newest reading: the tunnel process either exists at that instant or it does not.
    """
    fresh = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("ok"):
            continue
        v = row.get("vpn")
        if not isinstance(v, dict):
            continue
        try:
            ts = float(row["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= now - ts <= VPN_WINDOW_S and ts <= now + START_SLACK_S:
            fresh.append((ts, v))
    if not fresh:
        return 3, "network-care: no VPN reading in the last 30 minutes"
    fresh.sort(key=lambda item: item[0])
    ts, v = fresh[-1]
    ago = now - ts
    if ago > VPN_MAX_AGE_S:
        return 3, stale_message("VPN", ts, now)
    if not v.get("ps_ok"):
        return 3, "network-care: sing-box UNKNOWN (router process list not read)"
    if v.get("sing_box") is False:
        return 2, "network-care: sing-box NOT running on the router"
    tun = v.get("tun0")
    if tun in ("down", "absent"):
        return 2, f"network-care: tun0 {tun.upper()} on the router"
    if v.get("sing_box") is not True or tun != "up":
        return 3, "network-care: VPN state unreadable (unknown process or link)"
    if v.get("tun0_rx_bytes") is None or v.get("tun0_tx_bytes") is None:
        return 3, "network-care: tun0 traffic counters missing from the newest VPN reading"
    return 0, "network-care: VPN GREEN (sing-box running, tun0 up)"


def vpn(home):
    rows = router_readings(home)
    if rows is None:
        return 3
    code, message = vpn_state(rows, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


WIFI_MAX_AGE_S = 900         # the newest Wi-Fi radio reading must be this fresh, else UNKNOWN
WIFI_WINDOW_S = 30 * 60      # only readings from this window count


def wifi_state(rows, now):
    """Judge the Wi-Fi channel/noise/counter sub-reading from the router readings.

    Row shape: {"ts", "ok", "radios": [{"band", "channel", "freq_ghz", "noise_dbm", "stats"}, ...]}.
    Returns (code, message): 0 GREEN, 2 RED, 3 UNKNOWN. A missing, stale or incomplete reading
    is UNKNOWN; impossible channel or noise values are RED. This detects a dead sub-probe —
    the whole router read can still succeed while iwinfo or iwpriv silently yields nothing. A band
    that is absent from the newest read, or present with no channel and noise, is UNKNOWN naming the
    band: the router has one access point per band (``nb.EXPECTED_BANDS``), so a one-band row is a
    silent radio, never a quiet house.
    """
    fresh = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("ok"):
            continue
        radios = row.get("radios")
        if not isinstance(radios, list) or not radios:
            continue
        try:
            ts = float(row["ts"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= now - ts <= WIFI_WINDOW_S and ts <= now + START_SLACK_S:
            fresh.append((ts, radios, row.get("channel_crowd")))
    if not fresh:
        return 3, "network-care: no Wi-Fi channel/noise reading in the last 30 minutes"
    fresh.sort(key=lambda item: item[0])
    ts, radios, crowd = fresh[-1]
    ago = now - ts
    if ago > WIFI_MAX_AGE_S:
        return 3, stale_message("Wi-Fi radio", ts, now)
    parts = []
    missing = []
    missing_per = []

    for radio in radios:
        if not isinstance(radio, dict):
            return 3, "network-care: Wi-Fi radio reading unreadable"
        band, ch, noise = radio.get("band"), radio.get("channel"), radio.get("noise_dbm")
        if not band or not isinstance(ch, int) or not isinstance(noise, int):
            return 3, (f"network-care: {band or 'a'} GHz radio returned no channel or noise"
                       " in the newest router read")
        if ch < 1 or ch > 196 or noise >= 0 or noise < -120:
            return 2, f"network-care: impossible Wi-Fi channel {ch} or noise {noise} dBm on {band} GHz"
        parts.append(f"{band} GHz ch {ch}, noise {noise} dBm")
        stats = radio.get("stats")
        if not (isinstance(stats, dict) and isinstance(stats.get("tx_ok"), int)
                and isinstance(stats.get("tx_fail"), int)):
            missing.append(band)
        elif not isinstance(stats.get("tx_per"), (int, float)):
            missing_per.append(band)
    gone = [band for band in nb.EXPECTED_BANDS
            if band not in {radio.get("band") for radio in radios if isinstance(radio, dict)}]
    if gone:
        return 3, ("network-care: no radio reading for "
                   + ", ".join(f"{band} GHz" for band in gone)
                   + " in the newest router read (that radio or its iwinfo pass returned nothing)")
    if len(missing) == len(radios):
        return 3, "network-care: Wi-Fi transmission counters missing from the newest router read"
    if missing:
        return 3, ("network-care: Wi-Fi transmission counters missing on "
                   + ", ".join(f"{band} GHz" for band in missing) + " in the newest router read")
    if missing_per:
        return 3, ("network-care: Wi-Fi frame-loss rate missing on "
                   + ", ".join(f"{band} GHz" for band in missing_per)
                   + " in the newest router read (no PER in the driver's own line)")
    # The channel survey is a separate sub-read of the same pass: a crowded channel is a fact the
    # window shows, but a survey that yielded nothing is UNKNOWN, never "no neighbours".
    if not isinstance(crowd, dict):
        return 3, "network-care: channel survey missing from the newest router read"
    survey_missing = [band for band in nb.EXPECTED_BANDS
                      if not isinstance((crowd.get(band) or {}).get("others"), int)]
    if survey_missing:
        return 3, ("network-care: channel survey returned no neighbour count on "
                   + ", ".join(f"{band} GHz" for band in survey_missing))
    return 0, "network-care: Wi-Fi radio GREEN (" + "; ".join(parts) + ")"


def wifi(home):
    rows = router_readings(home)
    if rows is None:
        return 3
    code, message = wifi_state(rows, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def wifi_quality(home):
    import network_view as nv
    nv.ROUTER_LOG = home / "network" / "router.jsonl"
    code, message = nv.wifi_quality_state(time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


LOAD_MAX_AGE_S = 900         # the newest load reading must be this fresh, else UNKNOWN


def load_state(rows, now):
    """Judge the router's own load/free-RAM self-limit from the read-only readings.

    Row shape: {"ts", "router_load": {"load_5m", "load_1m", "mem_available_mb"}}. Returns
    (code, message): 0 GREEN, 2 RED, 3 UNKNOWN. The limit and the run walk are the same ones the
    window prints (``network_boundary.router_over_limit`` / ``load_run``): a short burst is GREEN
    with the breach named, because the 5-minute average the gate reads can spike for one sample;
    an unbroken run of over-limit samples spanning at least 30 minutes is RED. A skipped row
    carries no ``router_load``, so throttled reads neither raise nor hide the alarm; a gap longer
    than 20 minutes between load readings breaks the run rather than joining two breaches.
    """
    sample = nb.load_run(rows, now)
    if sample is None:
        return 3, "network-care: no router load reading in the last six hours"
    ago = sample["ago_s"]
    if ago > LOAD_MAX_AGE_S:
        return 3, stale_message("router load", now - ago, now)
    text = (f"load {sample['load']:.2f} (5 min), free RAM {sample['mem_mb']:.0f} MB; "
            f"limit load {nb.LOAD_LIMIT:g}, free RAM {nb.MEM_FLOOR_MB:.0f} MB")
    if not sample["over"]:
        return 0, f"network-care: router load GREEN ({text})"
    span = sample["span_s"]
    if span >= nb.LOAD_ALARM_SPAN_S:
        return 2, f"network-care: router over its self-limit for {span / 60:.0f} min ({text})"
    return 0, (f"network-care: router over its self-limit for {span / 60:.0f} min, "
               f"under the {nb.LOAD_ALARM_SPAN_S // 60} min alarm ({text})")


def load(home):
    rows = router_readings(home)
    if rows is None:
        return 3
    code, message = load_state(rows, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def last_answer_phrase(rows, name, now, horizon=86400.0):
    """When one device last answered a ping within the horizon, in plain words ("" when never)."""
    last = None
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("ts"), (int, float)):
            continue
        ts = row["ts"]
        if ts > now or now - ts > horizon:
            continue
        devs = row.get("devices")
        result = devs.get(name) if isinstance(devs, dict) else None
        if isinstance(result, dict) and nb.device_ping_answered(result) and (last is None or ts > last):
            last = ts
    if last is None:
        return ""
    return (f"{name} last answered {time.strftime('%H:%MZ', time.gmtime(last))} "
            f"({int((now - last) // 60)} min ago)")


def devices_state(rows, now):
    """Return 0 GREEN when all replies are usable, or 3 UNKNOWN with the reason."""
    readings, _, problem = nb.device_ping_sample(rows, now)
    if problem:
        return 3, f"network-care: {problem}"
    entries = sorted(readings.items())
    silent = [(name, problem) for name, result in entries
              if (problem := nb.device_ping_plain_problem(result))]
    # Sustained loss is named even while another device is silent: a sleeping iMac or a phone
    # off the Wi-Fi must not hide an open loss session (the iPad read 70-85% spaced loss for
    # hours on 2026-12-22 while iMac-Rozalia was asleep and android-… left the Wi-Fi). Silent
    # devices have no usable steady loss, so they contribute nothing here.
    attention = []
    for name, _ in entries:
        median, count = nb.device_median_steady_loss(rows, name, now)
        session, session_count, session_start = nb.device_steady_loss_session(rows, name, now)
        intermittent = nb.device_intermittent_steady_loss(rows, name, now)
        # A day-long median names the usual condition, a young open session the new one, and
        # an oscillating share (high loss in half of the newest passes) the device whose
        # clean passes keep resetting the session: each measure has its own minimum (12
        # readings for a 7 h median, 6 for a session, half of the newest 12 passes), and a
        # tighter measure is used when the earlier ones cannot see the condition.
        if median is not None and count >= nb.SUSTAINED_LOSS_MIN_ROWS \
                and median >= nb.SUSTAINED_LOSS_MIN:
            condition = (f"{name} {median:.0f}% median spaced loss over {count} readings "
                         f"over the last 7 h")
        elif session is not None:
            median, count = session, session_count
            # "at least": one reading under the mark ends the block, so its start is the latest
            # the session can have begun, never an overstatement of its length.
            condition = (f"{name} {median:.0f}% median spaced loss over {count} readings "
                         f"in an open loss session since at least "
                         f"{nb.since_clock(session_start, now)}")
        elif intermittent[0] is not None:
            median, lossy_n, window_n, span_s = intermittent
            condition = (f"{name} {median:.0f}% median spaced loss in {lossy_n} of the last "
                         f"{window_n} spaced reads over {max(1, int(span_s // 60))} min")
        else:
            continue
        peers = [(other, nb.device_median_steady_loss(rows, other, now)[0])
                 for other, _ in entries if other != name]
        peer_text = ", ".join(f"{other} {value:.0f}%" if value is not None else f"{other} unmeasured"
                              for other, value in peers)
        if any(value is not None and value >= nb.PEER_LOSS_MAX for _, value in peers):
            attention.append(f"{condition}, but other devices also lose ({peer_text}): "
                             f"a shared band or uplink, not this device alone")
        else:
            attention.append(f"{condition} while others answer "
                             f"({peer_text or 'no peer measured'}): the device drops echoes, "
                             f"not the network")
    if silent:
        problems = [f"{name} {problem}" for name, problem in silent]
        # Say when each silent device last answered, so "asleep since 02:21Z" is distinguishable
        # from "never answered in the last day". Plain text only; no addresses.
        seen = [t for name, _ in silent if (t := last_answer_phrase(rows, name, now))]
        tail = ("; " + "; ".join(seen)) if seen else ""
        # The UNKNOWN branch needs outage history more: one answered ping inside a long silence
        # (live 2026-12-15: iMac silent 22:41-00:42Z, one ok ping, silent again) otherwise reads
        # as just-answered from the tail alone.
        history = [h for name, _ in silent if (h := nb.device_outage_phrase(rows, name, now))]
        if history:
            tail += f"; history: {'; '.join(history)}"
        if attention:
            tail += f"; attention: {'; '.join(attention)}"
        return 3, "network-care: per-device ping UNKNOWN (" + "; ".join(problems) + ")" + tail
    parts = []
    for name, res in entries:
        plain = f"{name} {res['avg_ms']:.1f} ms burst avg"
        steady = nb.device_ping_steady_problem(res)
        plain += (f", {res['steady_avg_ms']:.1f} ms avg spaced out" if steady is None
                  else f", steady pass {steady}")
        parts.append(plain + f", {res['loss_pct']:.0f}% loss")
    history = [h for name, _ in entries if (h := nb.device_outage_phrase(rows, name, now))]
    tail = f"; history: {'; '.join(history)}" if history else ""
    if attention:
        tail += f"; attention: {'; '.join(attention)}"
    return 0, "network-care: devices GREEN (" + "; ".join(parts) + ")" + tail


def devices(home):
    try:
        rows = nb.read_device_ping_rows(home / "network" / "devices.jsonl")
    except (OSError, ValueError) as exc:
        print(f"network-care: per-device ping log unreadable: {exc}", file=sys.stderr)
        return 3
    code, message = devices_state(rows, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


PROBE_MAX_AGE_S = 900


def newest_probe_row(home):
    """The newest complete JSON line of network/probe.jsonl, read from the tail only (the file is large).

    The probe appends concurrently, so the last line can be a partial row mid-write; walk back to
    the newest line that parses (the previous row is still fresh) instead of failing the detector.
    A line can also start with a NUL run and carry a whole row behind it (a row allocated at a
    shutdown whose bytes never reached disk, overwritten by the next append). network_boundary
    strips that run and keeps the row, so this detector reads the same row the window shows; a
    line with no row behind it is still passed over.
    """
    with open(home / "network" / "probe.jsonl", "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 65536))
        lines = fh.read().decode("utf-8", "replace").splitlines()
    if size > 65536 and lines:
        lines = lines[1:]  # the first line in the tail window may be cut mid-row
    rows = nb.decode_json_lines("\n".join(lines))
    return rows[-1] if rows else None


def probe_state(row, now):
    """0 GREEN when the newest probe row is fresh and has the host block; 2 RED when a fresh row lacks it
    (the 0.2.0 probe is not what is writing); 3 UNKNOWN when there is no row or it is stale/unreadable."""
    if not isinstance(row, dict) or not isinstance(row.get("at"), str):
        return 3, "network-care: probe log has no readable newest row (UNKNOWN)"
    try:
        at = calendar.timegm(time.strptime(row["at"], "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        return 3, f"network-care: probe row time {row['at']!r} unreadable (UNKNOWN)"
    age = now - at
    if age < -60 or age > PROBE_MAX_AGE_S:
        return 3, f"network-care: newest probe row {row['at']} is {age:.0f} s old (UNKNOWN)"
    host = row.get("host")
    if not isinstance(host, dict) or "cpu_some10" not in host or "io_some10" not in host:
        return 2, f"network-care: probe row {row['at']} lacks the host block; the 0.2.0 probe is not writing (RED)"
    values = (host["cpu_some10"], host["io_some10"])
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
        return 3, f"network-care: probe row {row['at']} host block has a non-numeric pressure reading {values!r} (UNKNOWN)"
    internet = row.get("internet")
    sites = [site for site in internet.values() if isinstance(site, dict) and site.get("ok") is True] \
        if isinstance(internet, dict) else []
    lookups = [site.get("lookup_ms") for site in sites if "lookup_ms" in site]
    if any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in lookups):
        return 3, f"network-care: probe row {row['at']} has a non-numeric lookup_ms {lookups!r} (UNKNOWN)"
    if sites and not lookups:
        # The contract omits lookup_ms only when curl did not parse it, so a single missing site is not a fault;
        # every reachable site lacking it means the 0.2.0 name-lookup timing has stopped being written.
        return 2, f"network-care: probe row {row['at']} has no lookup_ms on any reachable site (RED)"
    peers = [site.get("remote_ip") for site in sites]
    if sites and any("remote_ip" not in site for site in sites):
        return 2, f"network-care: probe row {row['at']} has a reachable site without remote_ip (RED)"
    for peer in peers:
        try:
            if not isinstance(peer, str) or not peer:
                raise ValueError("empty or non-string peer")
            ipaddress.ip_address(peer)
        except ValueError:
            return 3, f"network-care: probe row {row['at']} has an unreadable remote_ip {peer!r} (UNKNOWN)"
    return 0, f"network-care: probe GREEN (row {row['at']}, host cpu {host['cpu_some10']:.1f} %, io {host['io_some10']:.1f} %)"


def probe(home):
    try:
        row = newest_probe_row(home)
    except (OSError, ValueError) as exc:
        print(f"network-care: probe log unreadable: {exc}", file=sys.stderr)
        return 3
    code, message = probe_state(row, time.time())
    print(message, file=sys.stderr if code else sys.stdout)
    return code


# 2.5 h: the producer runs every 2 h with up to 120 s timer jitter and a 90 s run
# timeout, so a healthy batch can be ~2.04 h old; at the old 3 h bound, one missed
# run still showed GREEN (4 h old) while the window already said UNKNOWN.
ENDPOINT_MAX_AGE_S = 2.5 * 3600


def endpoint_state(rows, now):
    """Judge the newest router eth0 round trip per PaperVPN endpoint.

    Row shape: {"at", "target", "from", "avg_ms", "loss", "packets",
    "handshake_ms"}. Returns (code, message): 0 GREEN when the newest batch (the
    latest stamp in the log) is fresh (under ENDPOINT_MAX_AGE_S) and every target
    in it answered both the eth0 ping and the direct TLS handshake; 3 UNKNOWN
    when there is no readable row, the newest batch is stale, or a target in it
    did not answer one of the two. Judging only the newest batch matters after
    an endpoint rotation: the retired address stops being written, and holding
    its last reading against us would keep this UNKNOWN forever. Rows whose
    stamp cannot be read are skipped. Never RED: a lost endpoint is a
    connectivity fact the window prints, not a detector fault.
    """
    timed = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            ts = nb.utc_epoch(row["at"])
            target = row["target"]
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not isinstance(target, str) or not target:
            continue
        timed.append((ts, target, row))
    if not timed:
        return 3, "network-care: no endpoint round-trip reading yet (UNKNOWN)"
    newest_ts = max(ts for ts, _, _ in timed)
    aged = now - newest_ts
    if aged > ENDPOINT_MAX_AGE_S or aged < -300:
        return 3, f"network-care: endpoint UNKNOWN (newest reading {aged / 3600:.1f} h old)"
    parts = []
    problems = []
    for ts, target, row in sorted((t for t in timed if t[0] == newest_ts), key=lambda t: t[1]):
        avg = row.get("avg_ms")
        if not isinstance(avg, (int, float)) or isinstance(avg, bool):
            problems.append(f"{target} no answer")
            continue
        loss = row.get("loss")
        loss_txt = f"{loss:g}% loss" if isinstance(loss, (int, float)) and not isinstance(loss, bool) else "loss UNKNOWN"
        hs = row.get("handshake_ms")
        if not isinstance(hs, (int, float)) or isinstance(hs, bool) or hs <= 0:
            problems.append(f"{target} direct handshake no answer")
            continue
        parts.append(f"{target} {avg:g} ms, {loss_txt}, handshake {hs:g} ms")
    if problems:
        return 3, "network-care: endpoint UNKNOWN (" + "; ".join(problems) + ")"
    return 0, "network-care: endpoint GREEN (" + "; ".join(parts) + ")"


def direct_handshake_state(rows, now):
    """Judge the newest router eth0 direct TLS handshake to ordinary hosts (gstatic, cloudflare).

    Row shape: {"at", "host", "from", "handshake_ms"}. Returns (code, message): 0 GREEN when the
    newest batch (the latest stamp in the log) is fresh (under ENDPOINT_MAX_AGE_S) and at least
    one host in it answered the direct TLS handshake; 3 UNKNOWN when there is no readable row,
    the newest batch is stale, or no host in it answered. One host timing out (cloudflare's
    direct handshake has timed out while gstatic answered) is named beside the reading, not
    held against the whole line; an all-unanswered or absent reading stays UNKNOWN. Never RED.
    """
    timed = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            ts = nb.utc_epoch(row["at"])
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        timed.append((ts, row))
    if not timed:
        return 3, "network-care: no direct ordinary-host handshake reading yet (UNKNOWN)"
    newest_ts = max(ts for ts, _ in timed)
    aged = now - newest_ts
    if aged > ENDPOINT_MAX_AGE_S or aged < -300:
        return 3, f"network-care: direct handshake UNKNOWN (newest reading {aged / 3600:.1f} h old)"
    answered = []
    silent = []
    for ts, row in timed:
        if ts != newest_ts:
            continue
        host = str(row.get("host") or "?")
        ms = row.get("handshake_ms")
        if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0:
            answered.append((host, float(ms)))
        else:
            silent.append(host)
    if not answered:
        return 3, ("network-care: direct handshake UNKNOWN (no answer from "
                   + ", ".join(sorted(silent)) + ")")
    parts = [f"{host} {ms:g} ms" for host, ms in sorted(answered)]
    tail = f"; no answer from {', '.join(sorted(silent))}" if silent else ""
    return 0, "network-care: direct handshake GREEN (" + "; ".join(parts) + tail + ")"


def endpoint(home):
    rows = router_readings(home, "endpoint-rtt.jsonl")
    if rows is None:
        return 3
    code, message = endpoint_state(rows, time.time())
    direct_rows = router_readings(home, "direct-handshake.jsonl")
    dcode, dmessage = direct_handshake_state(direct_rows, time.time())
    if dcode:
        code = 3
    message = f"{message}; {dmessage}"
    print(message, file=sys.stderr if code else sys.stdout)
    return code


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("what", choices=("window", "progress", "uplink", "vpn", "wifi", "wifi-quality", "load", "devices", "probe", "endpoint"))
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--repo", type=Path, required=True)
    ap.add_argument("--session", default="plants")
    a = ap.parse_args()
    if a.what == "uplink":
        return uplink(a.home)
    if a.what == "vpn":
        return vpn(a.home)
    if a.what == "wifi":
        return wifi(a.home)
    if a.what == "wifi-quality":
        return wifi_quality(a.home)
    if a.what == "load":
        return load(a.home)
    if a.what == "devices":
        return devices(a.home)
    if a.what == "probe":
        return probe(a.home)
    if a.what == "endpoint":
        return endpoint(a.home)
    return window(a.session, a.home, a.repo) if a.what == "window" else progress(a.home, a.repo)


if __name__ == "__main__":
    sys.exit(main())

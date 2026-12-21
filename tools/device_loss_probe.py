#!/usr/bin/env python3
"""Which named household device drops most, in one bounded ping shape each.

Read-only diagnostic for the network mind's iPad-Rozalia echo loss: pings each named device of
tools/network_devices.py with the same count and interval, and prints each device's loss and
average beside the others in the same run. Nothing is scanned, nothing on any device is changed,
and no address appears in the output.

  python3 tools/device_loss_probe.py                 # 30 echoes, 1 s apart, to every named device
  python3 tools/device_loss_probe.py --count 20 --interval 0.5 --device iPad-Rozalia
"""
import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import network_boundary as nb  # noqa: E402  - the shared ping decoder, the same one the window reads with
from network_devices import DEVICES  # noqa: E402  - the one list of named devices and addresses


def ping_loss(address, count, interval, timeout):
    """Return (loss_pct, avg_ms or None) from ping's own summary; (None, None) if it did not run."""
    try:
        done = subprocess.run(
            ["ping", "-q", "-n", "-c", str(count), "-i", str(interval), "-W", str(timeout), address],
            capture_output=True, text=True, timeout=count * interval + timeout + 5)
    except (OSError, subprocess.SubprocessError):
        return None, None
    reply = nb.decode_ping(done.stdout, done.returncode)
    if "loss_pct" not in reply:
        return None, None
    return reply["loss_pct"], reply.get("avg_ms")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--count", type=int, default=30)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--timeout", type=int, default=1)
    ap.add_argument("--device", action="append", help="only these devices (repeatable); default all named")
    a = nb.parse_argv(ap, None)
    chosen = [(name, address) for name, address, _mac in DEVICES
              if not a.device or name in a.device]
    with ThreadPoolExecutor(max_workers=len(chosen) or 1) as pool:
        results = list(pool.map(lambda d: ping_loss(d[1], a.count, a.interval, a.timeout), chosen))
    for (name, _address), (loss, avg) in zip(chosen, results):
        if loss is None:
            print(f"{name:28} UNKNOWN (ping did not run)")
            continue
        avg_txt = f"{avg:.0f} ms avg" if avg is not None else "no reply"
        print(f"{name:28} {loss:>5.1f}% loss, {avg_txt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

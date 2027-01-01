#!/usr/bin/env python3
"""Ambient grinds: record the house, grind it with gk, send the grind, delete the source.

Usage: ambient_grinds.py --site SITE_HOME [--seconds N] [--device SRC] [--dry-run]

Stages, each refusing to continue on failure:
  1. record   gk --record N (PipeWire capture of one house mic) into a private temp dir
  2. level    the recording must be audible (rms >= 8); a silent capture is kept and refused
  3. grind    gk -e SCRIPT SOURCE OUT.wav (one grind, WAV + MP3 beside it)
  4. send     mesh-tg --file OUT.mp3 to the owner's Telegram (skipped with --dry-run)
  5. delete   the source recording is removed only after a successful send
Every run writes SITE/ambient-grinds/last-run.json with stage results. No audio and no
transcript is written into that file, the repo, walls or chat. The source is never kept
on success; on failure it is kept only inside the private temp dir for inspection.
"""
import array
import datetime
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave

GK = "/home/mesh-home/gk-bot/gk"
MESH_TG = "mesh-tg"
DEFAULT_DEVICE = "alsa_input.pci-0000_2d_00.4.analog-stereo"
GRIND_SCRIPT = "grid 4"
MIN_RMS = 8


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def level(path: str) -> dict:
    """RMS and peak of a 16-bit WAV, read in bounded chunks (no audio leaves this function)."""
    with wave.open(path) as w:
        width, frames = w.getsampwidth(), w.getnframes()
        if width != 2:
            return {"ok": False, "reason": f"unsupported sample width {width}"}
        total, count, peak = 0, 0, 0
        while True:
            chunk = w.readframes(48000)
            if not chunk:
                break
            a = array.array("h", chunk)
            total += sum(x * x for x in a)
            count += len(a)
            if a:
                peak = max(peak, max(abs(x) for x in a))
    rms = math.sqrt(total / count) if count else 0.0
    return {"ok": rms >= MIN_RMS, "frames": frames, "rms": round(rms, 1), "peak": peak}


def run(cmd: list, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def main() -> int:
    opts = {"--site": None, "--seconds": "20", "--device": DEFAULT_DEVICE}
    argv = sys.argv[1:]
    dry_run = "--dry-run" in argv
    for key in opts:
        if key in argv:
            opts[key] = argv[argv.index(key) + 1]
    if opts["--site"] is None:
        print("usage: ambient_grinds.py --site SITE_HOME [--seconds N] [--device SRC] [--dry-run]", file=sys.stderr)
        return 64
    site, seconds, device = opts["--site"], int(opts["--seconds"]), opts["--device"]

    out_dir = os.path.join(site, "ambient-grinds")
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="ambient-", dir=os.environ.get("TMPDIR", "/var/tmp"))
    stages = {}
    result = {"started": now(), "device": device, "stages": stages, "delivered": False}
    src = os.path.join(work, "source.wav")
    try:
        rec = run([GK, "--record", str(seconds), "--record-device", device,
                   "--record-backend", "pw-record", "-e", GRIND_SCRIPT, src], timeout=seconds + 90)
        stages["record"] = {"rc": rec.returncode}
        # gk keeps a silent capture under recordings/; find what it wrote.
        kept = []
        for root, _, files in os.walk(work):
            kept += [os.path.join(root, f) for f in files if os.path.splitext(f)[1] == ".wav"]
        if not kept:
            stages["record"]["ok"] = False
            return finish(result, out_dir, 1)
        src = kept[0]
        lv = level(src)
        stages["level"] = lv
        if not lv["ok"]:
            stages["grind"] = {"skipped": "source silent"}
            return finish(result, out_dir, 2)

        out_wav = os.path.join(work, "grind.wav")
        g = run([GK, "-e", GRIND_SCRIPT, src, out_wav], timeout=600)
        stages["grind"] = {"rc": g.returncode, "ok": g.returncode == 0 and os.path.exists(out_wav)}
        if not stages["grind"]["ok"]:
            return finish(result, out_dir, 3)
        out_mp3 = os.path.splitext(out_wav)[0] + ".mp3"

        if dry_run:
            stages["send"] = {"skipped": "dry-run"}
            return finish(result, out_dir, 0, keep=src)

        s = run([MESH_TG, "--file", out_mp3, "ambient grind"], timeout=180)
        stages["send"] = {"rc": s.returncode, "ok": s.returncode == 0}
        if s.returncode != 0:
            return finish(result, out_dir, 4, keep=src)

        os.remove(src)
        stages["delete"] = {"ok": not os.path.exists(src)}
        result["delivered"] = True
        return finish(result, out_dir, 0)
    finally:
        if stages.get("delete", {}).get("ok") or not os.path.isdir(work):
            shutil.rmtree(work, ignore_errors=True)


def finish(result: dict, out_dir: str, code: int, keep: str | None = None) -> int:
    result["finished"] = now()
    result["exit"] = code
    if keep:
        result["kept_source"] = "private temp dir, not deleted"
    with open(os.path.join(out_dir, "last-run.json"), "w") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())

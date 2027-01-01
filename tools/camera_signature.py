"""Capture one camera frame and keep only a coarse scene signature.

The raw frame is written to a private temporary directory and deleted before the
program returns; only derived numbers leave this module: mean brightness and an
8x6 grid of brightness cells. That is enough to tell rooms and lighting apart
and to line up with a spatial label, and not enough to recognise a person.

Sources:
  webcam  a local V4L2 camera through fswebcam (default /dev/video0)
  mac     a macOS camera over ssh, using tools/mac_camera_snap.swift
          (macOS 10.13 has no imagesnap or ffmpeg; swiftc is enough)

Usage:
  python tools/camera_signature.py webcam [DEVICE]
  python tools/camera_signature.py mac USER@HOST
  python tools/camera_signature.py file FRAME.jpg     (derive only; keeps the file)

Only baseline JPEG is decoded, in the standard library. A progressive, lossless
or arithmetic JPEG (or a 12-bit one) is reported unavailable with its reason,
never a guessed grid; PNG and other formats are not read.

One JSON object per run goes to stdout. A failed capture prints a JSON object
with "status": "unavailable" and a reason; it never reports a fabricated
signature. An unreachable Mac also carries "reason_code": "mac_unreachable".
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

GRID_W = 8
GRID_H = 6
SWIFT_SOURCE = Path(__file__).with_name("mac_camera_snap.swift")


class JpegUnsupported(ValueError):
    """A JPEG this decoder does not read: progressive, lossless, arithmetic or 12-bit."""


def _huffman_table(counts: list[int], symbols: bytes) -> dict:
    """Canonical Huffman table keyed by (code length, code)."""
    table, code, idx = {}, 0, 0
    for length in range(1, 17):
        for _ in range(counts[length - 1]):
            table[(length, code)] = symbols[idx]
            idx += 1
            code += 1
        code <<= 1
    return table


class _Bits:
    """MSB-first bit reader over entropy-coded JPEG data: undoes 0xFF00 stuffing,
    flags a truncated scan once a marker or the data end is reached, and steps
    over RSTn markers."""

    def __init__(self, data: bytes, pos: int):
        self.data, self.pos, self.acc, self.n = data, pos, 0, 0
        self.truncated = False

    def bit(self) -> int:
        if self.n == 0:
            d, p = self.data, self.pos
            if p >= len(d):  # entropy data ended before the blocks did
                self.truncated = True
                return 0
            if d[p] == 0xFF:
                if p + 1 < len(d) and d[p + 1] == 0:
                    self.pos, self.acc = p + 2, 0xFF
                else:  # a marker ends the scan's data
                    self.truncated = True
                    self.acc = 0
            else:
                self.acc = d[p]
                self.pos = p + 1
            self.n = 8
        self.n -= 1
        return (self.acc >> self.n) & 1

    def bits(self, k: int) -> int:
        v = 0
        for _ in range(k):
            v = (v << 1) | self.bit()
        return v

    def restart(self) -> None:
        """Drop buffered bits and step past fill bytes and the next RSTn marker."""
        self.n = 0
        d, p = self.data, self.pos
        while p + 1 < len(d) and d[p] == 0xFF and d[p + 1] == 0xFF:
            p += 1
        if p + 1 < len(d) and d[p] == 0xFF and 0xD0 <= d[p + 1] <= 0xD7:
            p += 2
        self.pos = p


def _huff(bits: _Bits, table: dict) -> int:
    code = 0
    for length in range(1, 17):
        code = (code << 1) | bits.bit()
        sym = table.get((length, code))
        if sym is not None:
            return sym
    raise ValueError("invalid Huffman code in scan")


def _parse_jpeg_headers(data: bytes):
    """Walk the marker segments up to the first SOS. Returns frame, quant tables,
    Huffman tables, scan components, restart interval and the scan's data offset."""
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG (no SOI)")
    qt: dict[int, list[int]] = {}
    hts: dict[tuple[int, int], dict] = {}
    frame, restart, p = None, 0, 2
    while p + 4 <= len(data):
        if data[p] != 0xFF:
            raise ValueError("JPEG marker expected")
        m = data[p + 1]
        if m == 0xFF:
            p += 1
            continue
        if m == 0xD9:
            break
        if m == 0x01 or 0xD0 <= m <= 0xD7:
            p += 2
            continue
        seglen = int.from_bytes(data[p + 2:p + 4], "big")
        if p + 2 + seglen > len(data):
            raise ValueError(f"JPEG segment {m:#x} truncated: needs {seglen} bytes at {p}, file has {len(data)}")
        body = data[p + 4:p + 2 + seglen]
        if m == 0xDB:  # DQT
            i = 0
            while i < len(body):
                pq, tq = body[i] >> 4, body[i] & 15
                if pq == 0:
                    qt[tq] = list(body[i + 1:i + 65])
                    i += 65
                else:
                    qt[tq] = [int.from_bytes(body[i + 1 + 2 * k:i + 3 + 2 * k], "big") for k in range(64)]
                    i += 129
        elif m == 0xC4:  # DHT
            i = 0
            while i < len(body):
                tc, th = body[i] >> 4, body[i] & 15
                if i + 17 > len(body):
                    raise ValueError(f"JPEG Huffman table {tc},{th} truncated: needs 17 count bytes at {i}, segment has {len(body)}")
                counts = list(body[i + 1:i + 17])
                total = sum(counts)
                if i + 17 + total > len(body):
                    raise ValueError(f"JPEG Huffman table {tc},{th} claims {total} symbols but its segment has {len(body) - i - 17}")
                hts[(tc, th)] = _huffman_table(counts, body[i + 17:i + 17 + total])
                i += 17 + total
        elif m in (0xC0, 0xC1):  # baseline / extended sequential, Huffman, 8-bit
            if body[0] != 8:
                raise JpegUnsupported(f"JPEG precision {body[0]} not read")
            frame = {"h": int.from_bytes(body[1:3], "big"), "w": int.from_bytes(body[3:5], "big"), "comps": []}
            for c in range(body[5]):
                cid, hv, tq = body[6 + 3 * c], body[7 + 3 * c], body[8 + 3 * c]
                frame["comps"].append({"id": cid, "h": hv >> 4, "v": hv & 15, "tq": tq})
        elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            raise JpegUnsupported(f"JPEG marker {m:#x} (progressive, lossless or arithmetic) not read")
        elif m == 0xDD:  # DRI
            restart = int.from_bytes(body[0:2], "big")
        elif m == 0xDA:  # SOS
            if frame is None:
                raise ValueError("JPEG scan before frame header")
            ns = body[0]
            scan = [(body[1 + 2 * i], body[2 + 2 * i] >> 4, body[2 + 2 * i] & 15) for i in range(ns)]
            return frame, qt, hts, scan, restart, p + 2 + seglen
        p += 2 + seglen
    raise ValueError("JPEG has no scan")


def luma_block_means(data: bytes) -> tuple[list[list[float]], int, int]:
    """Mean luma of every 8x8 block of the first (luma) component of a baseline JPEG.
    Only the DC coefficient is kept: block mean = DC * quant[0] / 8 + 128. The AC
    coefficients are read to keep the bitstream in step, then discarded.
    Returns (block means, block rows, block columns) covering the image."""
    frame, qt, hts, scan, restart, start = _parse_jpeg_headers(data)
    comps = frame["comps"]
    if not comps:
        raise ValueError("JPEG frame has no components")
    by_id = {c["id"]: c for c in comps}
    luma = comps[0]
    hmax = max(c["h"] for c in comps)
    vmax = max(c["v"] for c in comps)
    if len(scan) == len(comps):
        mcux = -(-frame["w"] // (8 * hmax))
        mcuy = -(-frame["h"] // (8 * vmax))
    elif len(scan) == 1 and len(comps) == 1:  # non-interleaved single component: one block per MCU
        mcux, mcuy = -(-frame["w"] // 8), -(-frame["h"] // 8)
    else:
        raise JpegUnsupported("multi-scan JPEG not read")
    single = len(scan) == 1
    states = []
    for sid, td, ta in scan:
        c = by_id[sid]
        states.append({"c": c, "dc": hts[(0, td)], "ac": hts[(1, ta)], "pred": 0,
                       "h": 1 if single else c["h"], "v": 1 if single else c["v"],
                       "q0": qt[c["tq"]][0]})
    def ceil_div(a: int, b: int) -> int:
        return -(-a // b)
    # Luma blocks that cover the picture: ceil(ceil(size * sampling / max sampling) / 8).
    rows_out = ceil_div(ceil_div(frame["h"] * luma["v"], vmax), 8)
    cols_out = ceil_div(ceil_div(frame["w"] * luma["h"], hmax), 8)
    means = [[0.0] * (mcux * (1 if single else luma["h"])) for _ in range(mcuy * (1 if single else luma["v"]))]
    bits = _Bits(data, start)
    for mcu in range(mcux * mcuy):
        if restart and mcu and mcu % restart == 0:
            bits.restart()
            for st in states:
                st["pred"] = 0
        my, mx = divmod(mcu, mcux)
        for st in states:
            is_luma = st["c"] is luma
            for vb in range(st["v"]):
                for hb in range(st["h"]):
                    s = _huff(bits, st["dc"])
                    diff = 0
                    if s:
                        v = bits.bits(s)
                        diff = v if v >= 1 << (s - 1) else v - (1 << s) + 1
                    st["pred"] += diff
                    k = 1
                    while k < 64:  # AC coefficients: read past them, keep none
                        rs = _huff(bits, st["ac"])
                        r, sz = rs >> 4, rs & 15
                        if sz == 0:
                            if r == 15:
                                k += 16
                                continue
                            break
                        k += r + 1
                        bits.bits(sz)
                    if is_luma:
                        mean = st["pred"] * st["q0"] / 8 + 128
                        means[my * st["v"] + vb][mx * st["h"] + hb] = min(255.0, max(0.0, mean))
    if bits.truncated:
        raise ValueError("JPEG scan data truncated before the last block")
    return means, rows_out, cols_out


def signature(frame: Path) -> dict:
    """Brightness signature of a JPEG frame: mean luma per 8x8 block, averaged into an 8x6 grid.
    Decoded in the stdlib (no ffmpeg). Only derived numbers leave this function."""
    try:
        means, rows, cols = luma_block_means(Path(frame).read_bytes())
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise RuntimeError(f"jpeg decode failed: {type(exc).__name__}: {exc}") from exc
    grid = []
    for gy in range(GRID_H):
        r0, r1 = gy * rows // GRID_H, max(gy * rows // GRID_H + 1, (gy + 1) * rows // GRID_H)
        for gx in range(GRID_W):
            c0, c1 = gx * cols // GRID_W, max(gx * cols // GRID_W + 1, (gx + 1) * cols // GRID_W)
            vals = [means[r][c] for r in range(r0, r1) for c in range(c0, c1)]
            grid.append(int(round(sum(vals) / len(vals))))
    return {"grid": grid, "grid_w": GRID_W, "grid_h": GRID_H,
            "mean_luma": round(sum(grid) / len(grid), 2)}


def grid_distance(a: list[int], b: list[int]) -> float:
    """Mean absolute brightness difference between two signatures (0-255)."""
    if len(a) != len(b) or not a:
        raise ValueError("signatures differ in size")
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


WEBCAM_ATTEMPTS = 3
# Observed 2026-11-07: fswebcam exits 0 with "VIDIOC_S_INPUT: Device or resource busy"
# when the V4L2 device is still held just after a previous capture. A short pause lets it
# release; retries are bounded so a stuck device still reports unavailable.
WEBCAM_RETRY_PAUSE_S = 3.0


def _capture_webcam(out: Path, device: str, telemetry: dict) -> None:
    """One frame from fswebcam. fswebcam can exit 0 without writing a file
    (observed 1 in 30 on /dev/video0), so the file is checked, not the exit code.
    A nonzero exit is treated like a missing frame: check=False keeps the busy
    stderr count and the retry reachable. A missing frame is retried after a short
    pause before being reported as unavailable.
    telemetry is updated in place after every attempt (capture_attempts,
    busy_attempts), so a failed capture still carries its counts in the record."""
    last = ""
    busy = 0
    for attempt in range(WEBCAM_ATTEMPTS):
        if attempt:
            time.sleep(WEBCAM_RETRY_PAUSE_S)
        run = subprocess.run(["fswebcam", "-d", device, "-q", "-r", "640x480",
                              "--no-banner", "-S", "15", str(out)],
                             check=False, capture_output=True, text=True, timeout=60)
        stderr = run.stderr or ""
        if "Device or resource busy" in stderr:
            busy += 1
        telemetry.update(capture_attempts=attempt + 1, busy_attempts=busy)
        if out.is_file() and out.stat().st_size > 0:
            return
        last = stderr.strip()[-160:] or f"fswebcam exit {run.returncode}"
    if busy == WEBCAM_ATTEMPTS:
        # Every attempt found the input held: the input is missing, not a failed capture.
        raise DeviceBusy(f"{out.name}: V4L2 input busy on all {WEBCAM_ATTEMPTS} attempts: {last}")
    raise RuntimeError(f"fswebcam wrote no frame to {out.name} after {WEBCAM_ATTEMPTS} attempts"
                       + (f": {last}" if last else ""))


class DeviceUnreachable(RuntimeError):
    """The Mac did not answer: a failed or timed-out ssh/scp step, or ssh's own exit 255."""

    def __init__(self, message: str, stage: str | None = None):
        super().__init__(message)
        self.stage = stage


class DeviceNoCamera(RuntimeError):
    """The Mac answered but has no usable camera device (mac_camera_snap.swift exits 2 with "nodevice")."""


class DeviceCaptureIncomplete(RuntimeError):
    """The remote capture command succeeded, but its frame could not be retrieved."""


class DeviceBusy(RuntimeError):
    """The local webcam input stayed held by another process across every bounded attempt."""


def _capture_mac(out: Path, host: str) -> None:
    if not SWIFT_SOURCE.is_file():
        raise RuntimeError(f"missing {SWIFT_SOURCE}")
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host]
    remote = f"/tmp/mishe-cam-{int(time.time())}"

    def run_stage(stage: str, command: list[str], **kwargs):
        try:
            return subprocess.run(command, **kwargs)
        except subprocess.TimeoutExpired as exc:
            # Preserve which boundary failed, without dumping the full command (its
            # string form names the pin-local swift source path, which says nothing
            # to a reader and pushed the host out of the 300-char reason budget).
            raise DeviceUnreachable(
                f"{stage}: {command[0]} timed out after {exc.timeout}s to {host}", stage=stage) from exc
        except subprocess.CalledProcessError as exc:
            raise DeviceUnreachable(
                f"{stage}: {command[0]} exited {exc.returncode} to {host}", stage=stage) from exc
        except subprocess.SubprocessError as exc:
            raise DeviceUnreachable(f"{stage}: {type(exc).__name__} to {host}", stage=stage) from exc

    uploaded_ok = False
    try:
        uploaded = run_stage("upload", ["scp", "-q", "-o", "BatchMode=yes", str(SWIFT_SOURCE),
                             f"{host}:{remote}.swift"], capture_output=True, text=True, timeout=30)
        if uploaded.returncode != 0:
            # Without check=True: CalledProcessError's string dumps the whole scp
            # command (pin path included) and truncated at 300 chars, leaving the
            # signal detail as unreadable JSON. The stage + exit + host carry the fact.
            # Keep scp's own stderr tail too (2026-12-14 live: bare "exited 255" left a
            # sleeping Mac, a refused connection and an auth failure indistinguishable
            # in the pane; the map regex-reads the host IP from this reason, so the
            # tail goes last and stays short).
            text = (uploaded.stderr or "").strip() or (uploaded.stdout or "").strip()
            tail = " | ".join(text.splitlines()[-3:])[-160:]
            raise DeviceUnreachable(
                f"upload: scp exited {uploaded.returncode} to {host}" + (f": {tail}" if tail else ""),
                stage="upload")
        uploaded_ok = True
        run = run_stage(
            "remote_capture",
            [*ssh, f"cd /tmp && swiftc {remote}.swift -o {remote} && {remote} {remote}.jpg"],
            capture_output=True, text=True, timeout=180)
        if run.returncode == 255:  # ssh's own failure code: no connection to the Mac
            raise DeviceUnreachable("remote_capture: ssh exited 255", stage="remote_capture")
        if run.returncode == 4:
            # mac_camera_snap.swift exits 4 when the camera answered but produced no
            # frame (callback error, write failure, or 10 s timeout without a callback).
            # That is missing camera input (UNKNOWN), and its own message says why.
            text = (run.stderr or "").strip() or (run.stdout or "").strip()
            tail = " | ".join(text.splitlines()[-3:])[-300:]
            raise DeviceCaptureIncomplete(
                "remote capture reported no frame (rc=4)" + (f": {tail}" if tail else ""))
        if run.returncode != 0:
            # Keep the Mac's own stderr tail: an rc alone cannot tell a swiftc error from a camera refusal.
            # 2026-11-27: rc=2 with empty stderr left the RED unit bare; fall back to the stdout tail.
            text = (run.stderr or "").strip() or (run.stdout or "").strip()
            tail = " | ".join(text.splitlines()[-3:])[-300:]
            if run.returncode == 2 and "nodevice" in text:
                # The Mac is reachable but has no camera (AVCaptureDevice nil): device-side, not a crash.
                raise DeviceNoCamera(f"Mac has no camera device: {tail}"[:300])
            raise RuntimeError(f"remote capture failed rc={run.returncode}" + (f": {tail}" if tail else ""))
        fetched = run_stage(
            "frame_fetch", ["scp", "-q", "-o", "BatchMode=yes", f"{host}:{remote}.jpg", str(out)],
            capture_output=True, text=True, timeout=60)
        if fetched.returncode == 255:
            raise DeviceUnreachable("frame_fetch: scp exited 255", stage="frame_fetch")
        if fetched.returncode != 0:
            text = (fetched.stderr or "").strip() or (fetched.stdout or "").strip()
            tail = " | ".join(text.splitlines()[-3:])[-130:]
            said = " | ".join(((run.stdout or "") + (run.stderr or "")).strip().splitlines()[-2:])[-90:]
            raise DeviceCaptureIncomplete(
                f"fetching remote frame failed rc={fetched.returncode}" + (f": {tail}" if tail else "")
                + "; remote capture printed: " + (said or "nothing"))
    finally:
        # Nothing remote exists to remove when the upload itself failed; an ssh
        # cleanup against an unreachable Mac only burns its ConnectTimeout.
        if uploaded_ok:
            try:  # best-effort cleanup; a timed-out rm must not mask the capture's own failure code
                subprocess.run([*ssh, f"rm -f {remote} {remote}.swift {remote}.jpg"],
                               capture_output=True, timeout=30)
            except subprocess.SubprocessError:
                pass


def run(source: str, host: str | None, device: str, frame: Path | None) -> dict:
    record: dict = {"captured_at_epoch_s": round(time.time(), 1), "source": source}
    tmp = Path(tempfile.mkdtemp(prefix="camsig-"))
    capture: dict = {}  # filled by the capture step; kept on failure so the record shows what was tried
    try:
        if source == "file":
            if frame is None:
                return {**record, "status": "unavailable", "reason": "no frame given"}
            image = frame
        else:
            image = tmp / "frame.jpg"
            if source == "webcam":
                _capture_webcam(image, device, capture)
            elif source == "mac":
                if not host:
                    return {**record, "status": "unavailable", "reason": "mac needs USER@HOST"}
                _capture_mac(image, host)
        return {**record, "status": "ok", **capture, **signature(image)}
    except DeviceUnreachable as exc:
        if exc.stage:
            capture["failure_stage"] = exc.stage
        return {**record, **capture, "status": "unavailable", "reason_code": "mac_unreachable",
                "reason": f"{type(exc).__name__}: {exc}"[:300]}
    except DeviceNoCamera as exc:
        return {**record, **capture, "status": "unavailable", "reason_code": "mac_no_camera",
                "reason": f"{type(exc).__name__}: {exc}"[:300]}
    except DeviceCaptureIncomplete as exc:
        return {**record, **capture, "status": "unavailable", "reason_code": "mac_capture_incomplete",
                "reason": f"{type(exc).__name__}: {exc}"[:300]}
    except DeviceBusy as exc:
        return {**record, **capture, "status": "unavailable", "reason_code": "device_busy",
                "reason": f"{type(exc).__name__}: {exc}"[:300]}
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return {**record, **capture, "status": "unavailable",
                "reason": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str]) -> int:
    """Fixed positions: SOURCE [TARGET]; TARGET is a host, a device or a file."""
    source = argv[0] if argv else ""
    target = argv[1] if len(argv) > 1 else None
    if source not in ("webcam", "mac", "file"):
        print(json.dumps({"status": "unavailable", "reason": "usage: SOURCE [TARGET]"}))
        return 2
    result = run(source,
                 target if source == "mac" else None,
                 target if source == "webcam" and target else "/dev/video0",
                 Path(target) if source == "file" and target else None)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""One tick of the frame-label calibration loop (see frame_label.py for the rules).

  1. sweep frames older than 24 h;
  2. apply Ilya's Telegram replies (~/.mesh/tg-replies.jsonl, written by mesh-voice-rx);
  3. for each camera room whose newest signature changed noticeably versus the previous one,
     build a candidate, let frame_label.decide/reserve gate it (cap 3/8 h persisted BEFORE send),
     capture a fresh frame into a private dir, send it with `mesh-tg --file` to Ilya's own chat,
     and record the Telegram message id.

Usage: python tools/frame_label_tick.py [--dry]   (site from MISHE_SEED_HOME / MISHE_TAUFTAUF_HOME)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import frame_label as fl  # noqa: E402

CHANGE_MIN = 0.06
# Camera sources per room. The Mac target is NOT named here: it is house data in
# SITE/spatial/work/household/rooms.json, the same file the collector reads, so an
# address change is made once. ROOMS keeps only what is code: the calibration room
# id and the capture source.
ROOMS = {"living room": (fl.LIVING, "webcam"), "bedroom": (fl.BEDROOM, "mac")}
ROOMS_FILE = "spatial/work/household/rooms.json"
REPLIES = Path.home() / ".mesh" / "tg-replies.jsonl"


def site_home() -> Path:
    if "--site" in sys.argv:
        return Path(sys.argv[sys.argv.index("--site") + 1])
    return Path(os.environ.get("MISHE_SEED_HOME") or os.environ["MISHE_TAUFTAUF_HOME"])


def room_targets(site: Path) -> dict:
    """room name -> rooms.json target (the Mac host for source "mac", None for a webcam).

    Missing or malformed rooms.json is no target: capture then fails closed like an
    unreachable host, never a guessed address.
    """
    try:
        rooms = json.loads((site / ROOMS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    return {r.get("name"): r.get("target") for r in rooms if isinstance(r, dict)}


def newest_change(site: Path, room: str):
    rows = []
    try:
        for ln in (site / "spatial/work/household/signatures.jsonl").read_text().splitlines()[-400:]:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if r.get("status") == "ok" and r.get("room") == room and r.get("grid") and not r.get("dark_flat"):
                rows.append(r)
    except OSError:
        return None
    if len(rows) < 2:
        return None
    a, b = rows[-2], rows[-1]
    if len(a["grid"]) != len(b["grid"]) or b["captured_at_epoch_s"] - a["captured_at_epoch_s"] > 3 * 3600:
        return None
    ch = sum(abs(x - y) for x, y in zip(a["grid"], b["grid"])) / len(a["grid"]) / 255.0
    return b["captured_at_epoch_s"], ch


def _receipt(site: Path, row: dict) -> None:
    d = fl._dir(site)
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "replies-consumed.jsonl", "a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def apply_replies(site: Path, now: float | None = None) -> int:
    """Apply new reply rows; one durable receipt per row (applied/unmatched/malformed), plus
    an input_missing receipt when the replies file cannot be read.

    The offset advances per handled line, after its receipt, so a later unreadable or
    malformed line cannot make handled rows look unhandled: the previous code saved the
    offset only at the end and skipped malformed lines there, so one non-JSON line replayed
    every good reply after it on every tick, forever.
    """
    now = time.time() if now is None else now
    off_f = fl._dir(site) / "replies.offset"
    try:
        off = int(off_f.read_text())
    except (OSError, ValueError):
        off = 0
    try:
        data = REPLIES.read_bytes()
    except OSError as e:
        _receipt(site, {"t": now, "result": "input_missing", "err": str(e)[:120]})
        return 0
    fl._dir(site).mkdir(parents=True, exist_ok=True)
    n = 0
    pos = off
    for raw in data[off:].splitlines(keepends=True):
        pos += len(raw)
        ln = raw.decode("utf-8", "replace")
        try:
            r = json.loads(ln)
            mid, text = r["reply_to"], r.get("text", "")
        except (ValueError, KeyError, TypeError):
            _receipt(site, {"t": now, "result": "malformed", "line": ln[:120]})
        else:
            ok = fl.apply_reply(site, mid, text)
            n += bool(ok)
            _receipt(site, {"t": now, "result": "applied" if ok else "unmatched",
                            "reply_to": mid, "message_id": r.get("message_id")})
        off_f.write_text(str(pos))
    return n


def capture(room_name: str, out: Path, site: Path) -> bool:
    import camera_signature as cs
    _, source = ROOMS[room_name]
    try:
        if source == "webcam":
            cs._capture_webcam(out, "/dev/video0", {})
        else:
            host = room_targets(site).get(room_name)
            if not host:  # no configured Mac: fail closed, never a remembered address
                return False
            cs._capture_mac(out, host)
    except Exception:
        return False
    return out.is_file() and out.stat().st_size > 0


def send_photo(path: Path, caption: str) -> tuple[int | None, str]:
    p = subprocess.run(["mesh-tg", "--file", str(path), caption], capture_output=True, text=True, timeout=400)
    m = re.search(r"msg_id=(\d+)", p.stdout)
    return (int(m.group(1)) if p.returncode == 0 and m else None), (p.stderr or p.stdout)[-120:]


def tick(site: Path, dry: bool = False, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    out = {"swept": fl.sweep(site, now), "labels": apply_replies(site, now), "sent": None, "skipped": {}}
    out["stale_labels"] = [r["det"] for r in fl.stale_labels(fl.read_ledger(site))]
    fdir = fl._dir(site) / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    os.chmod(fdir, 0o700)
    for room_name, (room, _) in ROOMS.items():
        nc = newest_change(site, room_name)
        if not nc or nc[1] < CHANGE_MIN:
            out["skipped"][room] = "no change" if nc else "no signatures"
            continue
        det = f"{room}-{int(nc[0])}"
        if any(r.get("det") == det for r in fl.read_ledger(site)):
            out["skipped"][room] = "already handled"
            continue
        frame = fdir / f"{det}.jpg"
        cand = {"det": det, "room": room, "camera": ROOMS[room_name][1], "probs": {}, "frame": str(frame)}
        d = fl.decide(site, cand, now)
        if not d["send"]:
            out["skipped"][room] = d["reason"]
            continue
        if dry:
            out["skipped"][room] = "dry: would send"
            continue
        if not fl.reserve(site, cand, now):
            continue
        if not capture(room_name, frame, site):
            fl.record_send_failed(site, det, "capture failed", now)
            out["skipped"][room] = "capture failed"
            continue
        hhmm = time.strftime("%H:%M", time.gmtime(now))
        mid, why = send_photo(frame, f"Кто это? ({room}, {hhmm}Z) Ответь реплаем: ilya / rozalia / bruno / никого / other")
        if mid is None:
            fl.record_send_failed(site, det, why, now)
            fl._delete_frame(frame)
            out["skipped"][room] = "send failed"
            continue
        fl.record_sent(site, det, mid, now)
        out["sent"] = {"det": det, "msg": mid}
        break
    return out


if __name__ == "__main__":
    res = tick(site_home(), dry="--dry" in sys.argv)
    print(json.dumps(res))
    # signal run maps exit 2 to RED: an uncorrected stale label keeps the signal RED until label_correction
    sys.exit(2 if res.get("stale_labels") else 0)

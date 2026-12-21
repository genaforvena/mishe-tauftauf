#!/usr/bin/env python3
"""Quiet-room self-test and calibration for the household ears and mouth.

When the living room is silent, Mishe can say a known Russian phrase through the
Note3 or the Bose speaker, let the resident listener transcribe it through the Bose
microphone, and compare what was heard with what was said. The test's transcript is
diverted out of the household stream into ``selftest-captured.jsonl`` while
``selftest.window.json`` covers the test interval, so a self-test never looks like
room talk, never triggers the call watcher and never enters the daily digest.

The quiet gate is strict because a self-test speaking over people or a loud TV is
both disturbing and meaningless:
- the listener status is fresh, LISTENING and has no capture error;
- no quiet.flag / speech-quiet.json, no speaking.lock and no other self-test;
- the recent listener rows carry no transcribed speech (NO_HINT/HINT) and each
  has RMS below QUIET_MAX_RMS (a loud TV with no transcribed words is not silent).

The latest calibration summary is ``SITE_HOME/spatial/work/household/selftest.json``
and each device test appends a row to ``selftest.jsonl``. A quiet-room listener tick
calls ``auto_due`` and spawns ``auto`` when the room has been quiet after recent
household talk and the last test is older than AUTO_EVERY_S.

Usage:
  python tools/household_selftest.py run [--site SITE] [--via note3|bose|both]
        [--text "..."] [--quiet-s 45] [--timeout 25]
  python tools/household_selftest.py auto [--site SITE]
  python tools/household_selftest.py status [--site SITE]
"""
from __future__ import annotations

import argparse
import difflib
import fcntl
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if "household_responder" in sys.modules:
    hr = sys.modules["household_responder"]
else:
    _spec = importlib.util.spec_from_file_location("household_responder", _HERE / "household_responder.py")
    hr = importlib.util.module_from_spec(_spec)
    sys.modules["household_responder"] = hr
    _spec.loader.exec_module(hr)
ht = hr.ht
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import audio_hint as ah  # noqa: E402

WORK = hr.WORK
STATUS_NAME = "audio-listener-status.json"
AUDIO_LOG = "audio.jsonl"
SELFTEST_LOCK = "selftest.lock"
WINDOW_NAME = hr.SELFTEST_WINDOW
RESULT_NAME = "selftest.json"
HISTORY_NAME = "selftest.jsonl"
AUTO_NAME = "selftest.auto.json"
CAPTURE_NAME = ah.SELFTEST_CAPTURE
TEST_PHRASE = "Проверка слуха: раз, два, три, четыре, пять."
QUIET_S = 45.0
QUIET_MAX_RMS = 250.0
STATUS_MAX_AGE_S = 60.0
#: Auto self-test only runs in a room that was active recently (someone lives here,
#: not an empty night house) and at most once per this interval.
AUTO_EVERY_S = 6 * 3600
AUTO_ATTEMPT_S = 600.0
AUTO_ACTIVE_S = 3 * 3600
AUTO_QUIET_S = 45.0
WINDOW_S = 30.0
TAIL_BYTES = 512 * 1024
_WORD_RE = re.compile(r"[0-9a-zA-Zа-яёА-ЯЁ]+")


def _work(site: Path) -> Path:
    return site / WORK


def tail_rows(path: Path, max_bytes: int = TAIL_BYTES) -> list[dict]:
    """The newest JSONL rows that fit a bounded tail read (never the whole 60 MB log)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > max_bytes:
                fh.seek(size - max_bytes)
            data = fh.read()
    except OSError:
        return []
    lines = data.split(b"\n")
    if size > max_bytes and lines:
        lines = lines[1:]  # first line can be a cut record
    rows = []
    for raw in lines:
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def norm_words(text: str) -> list[str]:
    return [w.casefold().replace("ё", "е") for w in _WORD_RE.findall(text)]


def compare(expected: str, heard: str) -> dict:
    """Word accuracy (in-order expected words heard) and character similarity."""
    exp, got = norm_words(expected), norm_words(heard)
    sm = difflib.SequenceMatcher(None, exp, got, autojunk=False)
    matched = sum(block.size for block in sm.get_matching_blocks())
    chars = difflib.SequenceMatcher(None, " ".join(exp), " ".join(got), autojunk=False).ratio()
    return {"word_accuracy": round(matched / max(1, len(exp)), 3),
            "char_similarity": round(chars, 3),
            "expected_words": len(exp), "heard_words": len(got)}


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _speaking_lock_active(site: Path, now: float) -> bool:
    try:
        return float((_work(site) / hr.SPEAK_LOCK).read_text().strip()) > now
    except (OSError, ValueError):
        return False


def quiet_report(site: Path, now: float | None = None, quiet_s: float = QUIET_S,
                 quiet_max: float = QUIET_MAX_RMS, status: dict | None = None) -> dict:
    """Whether the living room is proven quiet enough to speak a calibration phrase."""
    now = time.time() if now is None else now
    out: dict = {"quiet": False, "reason": "", "now": round(now, 1)}
    if hr.quiet(site):
        out["reason"] = "quiet flag present"
        return out
    if hr.selftest_active(site, now):
        out["reason"] = "self-test already in progress"
        return out
    if _speaking_lock_active(site, now):
        out["reason"] = "a spoken line is in flight"
        return out
    doc = status if status is not None else _read_json(_work(site) / STATUS_NAME)
    if not isinstance(doc, dict):
        out["reason"] = "no listener status (UNKNOWN)"
        return out
    try:
        age = now - float(doc.get("t"))
    except (TypeError, ValueError):
        out["reason"] = "listener status has no time (UNKNOWN)"
        return out
    if age > STATUS_MAX_AGE_S:
        out["reason"] = f"listener status stale ({round(age)} s old, UNKNOWN)"
        return out
    if doc.get("state") != "LISTENING":
        out["reason"] = f"listener state {doc.get('state')}"
        return out
    if doc.get("capture_error"):
        out["reason"] = f"listener capture error: {str(doc.get('capture_error'))[:120]}"
        return out
    rows = [r for r in tail_rows(_work(site) / AUDIO_LOG)
            if isinstance(r.get("t"), (int, float)) and now - quiet_s <= float(r["t"]) <= now
            and r.get("status") != "SELFTEST"]
    if len(rows) < 2:
        out["reason"] = "not enough recent listener rows to prove silence (UNKNOWN)"
        return out
    newest = max(float(r["t"]) for r in rows)
    if now - newest > 20.0:
        out["reason"] = f"listener rows stale ({round(now - newest)} s old, UNKNOWN)"
        return out
    for r in rows:
        if r.get("status") in ("NO_HINT", "HINT") or r.get("words"):
            out["reason"] = f"speech heard at {ht.stamp_utc(float(r['t']))}Z"
            return out
        if float(r.get("rms") or 0) >= quiet_max:
            out["reason"] = (f"room level RMS {round(float(r.get('rms') or 0))} above "
                             f"{quiet_max:g} at {ht.stamp_utc(float(r['t']))}Z")
            return out
    levels = sorted(float(r.get("rms") or 0) for r in rows)
    mid = len(levels) // 2
    median = levels[mid] if len(levels) % 2 else (levels[mid - 1] + levels[mid]) / 2
    out.update(quiet=True, reason="quiet", rows=len(rows),
               noise_floor_rms=round(median, 1),
               quiet_s=quiet_s)
    return out


def _window_path(site: Path) -> Path:
    return _work(site) / WINDOW_NAME


def _capture_path(site: Path) -> Path:
    return _work(site) / CAPTURE_NAME


def _write_window(site: Path, window_id: str, since: float, until: float) -> None:
    p = _window_path(site)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": window_id, "since": since, "until": until}) + "\n",
                   encoding="utf-8")
    os.replace(tmp, p)


def _captured(site: Path, window_id: str, since_t: float | None = None) -> list[dict]:
    rows = [r for r in tail_rows(_capture_path(site))
            if r.get("id") == window_id and isinstance(r.get("text"), str) and r["text"].strip()
            and (since_t is None or float(r.get("t") or 0) >= since_t)]
    rows.sort(key=lambda r: float(r.get("t") or 0))
    return rows


def _join_heard(rows: list[dict]) -> str:
    """Join overlapping segments' text without repeating the boundary word twice."""
    words: list[str] = []
    for row in rows:
        for w in str(row.get("text") or "").split():
            if not words or words[-1].casefold() != w.casefold():
                words.append(w)
    return " ".join(words)


def play_note3(text: str) -> int:
    return hr._play_note3(text)


def play_bose(text: str) -> int:
    return hr.play_bose_while_listening(text)


PLAYERS = {"note3": play_note3, "bose": play_bose}


def _wait_rows(site: Path, window_id: str, since_t: float, timeout: float, settle_s: float,
               sleep=time.sleep, clock=time.time) -> list[dict]:
    """Collect this device test's diverted rows until quiet for ``settle_s`` or ``timeout``."""
    deadline = clock() + max(0.0, timeout)
    rows: list[dict] = []
    last_change = clock()
    while clock() < deadline:
        new = _captured(site, window_id, since_t)
        if len(new) != len(rows):
            rows, last_change = new, clock()
        elif rows and clock() - last_change >= settle_s:
            break
        sleep(min(0.5, max(0.01, deadline - clock())))
    return _captured(site, window_id, since_t)


def _speech_level(site: Path, since: float, until: float) -> float | None:
    rows = [r for r in tail_rows(_work(site) / AUDIO_LOG)
            if isinstance(r.get("t"), (int, float)) and since - 1 <= float(r["t"]) <= until + 10
            and isinstance(r.get("rms"), (int, float))]
    if not rows:
        return None
    return round(max(float(r["rms"]) for r in rows), 1)


def _write_result(site: Path, summary: dict) -> None:
    p = _work(site) / RESULT_NAME
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _append_history(site: Path, row: dict) -> None:
    with (_work(site) / HISTORY_NAME).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def _one_test(site: Path, device: str, text: str, quiet: dict, timeout: float,
              settle_s: float, window_id: str, sleep, clock) -> dict:
    now = clock()
    rc = PLAYERS[device](text)
    if rc != 0:
        row = {"t": round(now, 1), "via": device, "ok": False, "text": text, "heard": "",
               "word_accuracy": 0.0, "char_similarity": 0.0, "error": f"play failed rc={rc}",
               "noise_floor_rms": quiet.get("noise_floor_rms"), "window": [now, now]}
        _append_history(site, row)
        return row
    rows = _wait_rows(site, window_id, now, timeout, settle_s, sleep=sleep, clock=clock)
    end = clock()
    heard = _join_heard(rows)
    stats = compare(text, heard)
    latency = round(max(0.0, max((float(r.get("t") or 0) for r in rows), default=now) - now), 1)
    speech_rms = _speech_level(site, now, end + 1)
    row = {"t": round(now, 1), "via": device, "ok": bool(heard) and stats["word_accuracy"] >= 0.5,
           "text": text, "heard": heard, **stats,
           "latency_s": latency, "speech_rms": speech_rms,
           "noise_floor_rms": quiet.get("noise_floor_rms"),
           "window": [round(now, 1), round(end, 1)]}
    _append_history(site, row)
    return row


def run(site: Path, via: str = "note3", text: str = TEST_PHRASE, quiet_s: float = QUIET_S,
        timeout: float = 25.0, settle_s: float = 8.0, now: float | None = None,
        dry_run: bool = False) -> dict:
    """Run the quiet-room self-test for one or both outputs; returns the summary dict."""
    site = Path(site)
    now = time.time() if now is None else now
    lock_path = _work(site) / SELFTEST_LOCK
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = lock_path.open("a")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return {"t": round(now, 1), "ok": False, "ran": False, "status": "busy",
                "reason": "another self-test is running"}
    try:
        qr = quiet_report(site, now, quiet_s=quiet_s)
        if not qr["quiet"]:
            return {"t": round(now, 1), "ok": False, "ran": False, "status": "not-quiet",
                    "reason": qr["reason"], "quiet": qr}
        devices = ["note3", "bose"] if via == "both" else [via]
        if dry_run:
            return {"t": round(now, 1), "ok": True, "ran": False, "status": "dry-run",
                    "via": via, "text": text, "quiet": qr}
        tests = []
        window_id = f"run-{int(now)}"
        max_until = now + len(devices) * (timeout + 5.0) + 5.0
        _write_window(site, window_id, now, max_until)
        try:
            for i, device in enumerate(devices):
                if i:
                    time.sleep(1.0)  # let the previous phrase finish before the next device
                tests.append(_one_test(site, device, text, qr, timeout, settle_s,
                                       window_id, sleep=time.sleep, clock=time.time))
        finally:
            # Keep the doc so a delayed listener still diverts segments whose capture time
            # falls in the run, but end the mouth guard now instead of at max_until.
            _write_window(site, window_id, now, max(now + 0.1, time.time()))
        ok = bool(tests) and all(t.get("ok") for t in tests)
        floor = qr.get("noise_floor_rms")
        gate = None
        if isinstance(floor, (int, float)) and not isinstance(floor, bool):
            gate = round(min(300.0, max(80.0, 1.5 * float(floor))), 1)
        summary = {"t": round(time.time(), 1), "ok": ok, "ran": True, "status": "ok" if ok else "failed",
                   "via": via, "text": text, "quiet": qr, "tests": tests,
                   "calibrated_listener_gate_rms": gate}
        _write_result(site, summary)
        return summary
    finally:
        fcntl.flock(lock_fh, fcntl.LOCK_UN)
        lock_fh.close()


def _last_result_time(site: Path) -> float | None:
    doc = _read_json(_work(site) / RESULT_NAME)
    try:
        return float(doc["t"]) if isinstance(doc, dict) else None
    except (KeyError, TypeError, ValueError):
        return None


def _last_speech_time(site: Path, now: float) -> float | None:
    times = [float(r["t"]) for r in tail_rows(_work(site) / AUDIO_LOG)
             if isinstance(r.get("t"), (int, float)) and float(r["t"]) <= now
             and r.get("status") != "SELFTEST"
             and (r.get("status") in ("NO_HINT", "HINT") or r.get("words"))]
    return max(times) if times else None


def auto_due(site: Path, now: float, status: dict | None = None) -> tuple[bool, str]:
    """Whether the listener status tick should start a calibration test now."""
    attempt = _read_json(_work(site) / AUTO_NAME)
    try:
        if isinstance(attempt, dict) and now - float(attempt.get("t", 0)) < AUTO_ATTEMPT_S:
            return False, "auto attempt ran recently"
    except (TypeError, ValueError):
        pass
    last = _last_result_time(site)
    if last is not None and now - last < AUTO_EVERY_S:
        return False, "self-test ran recently"
    spoken = _last_speech_time(site, now)
    if spoken is None or now - spoken > AUTO_ACTIVE_S:
        return False, "no recent household speech (not testing an empty room)"
    qr = quiet_report(site, now, quiet_s=AUTO_QUIET_S, status=status)
    if not qr["quiet"]:
        return False, qr["reason"]
    return True, "room quiet after recent speech"


def spawn_auto(site: Path) -> subprocess.Popen:
    """Start the detached auto self-test and stamp the attempt time."""
    p = _work(site) / AUTO_NAME
    p.write_text(json.dumps({"t": round(time.time(), 1)}) + "\n", encoding="utf-8")
    log = _work(site) / "selftest-auto.log"
    with log.open("ab") as fh:
        return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "auto",
                                 "--site", str(site)], stdin=subprocess.DEVNULL,
                                stdout=fh, stderr=fh, start_new_session=True, close_fds=True)


def status(site: Path) -> dict:
    doc = _read_json(_work(site) / RESULT_NAME)
    now = time.time()
    return {"now": round(now, 1), "quiet": quiet_report(site, now), "selftest": doc,
            "auto_due": auto_due(site, now)}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--site")
    r.add_argument("--via", choices=["note3", "bose", "both"], default="note3")
    r.add_argument("--text", default=TEST_PHRASE)
    r.add_argument("--quiet-s", type=float, default=QUIET_S)
    r.add_argument("--timeout", type=float, default=25.0)
    r.add_argument("--dry-run", action="store_true")
    a = sub.add_parser("auto")
    a.add_argument("--site")
    st = sub.add_parser("status")
    st.add_argument("--site")
    args = ht.parse_argv(p, argv)
    site = hr.site_root(getattr(args, "site", None))
    if args.cmd == "run":
        out = run(site, via=args.via, text=args.text, quiet_s=args.quiet_s,
                  timeout=args.timeout, dry_run=args.dry_run)
        print(json.dumps(out, ensure_ascii=False, sort_keys=True))
        return 0 if out.get("ok") or out.get("status") == "dry-run" else 3
    if args.cmd == "auto":
        out = run(site, via="both", quiet_s=AUTO_QUIET_S)
        print(json.dumps(out, ensure_ascii=False, sort_keys=True))
        return 0
    print(json.dumps(status(site), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

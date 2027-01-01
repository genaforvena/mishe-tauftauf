#!/usr/bin/env python3
"""Detector: does Mishe's voice still reach the room through the speaker, with the Note3 only as fallback?

Why this exists (Ilya, 2026-12-19): "if bose available (and it should be mostly available) - talk
through it and listen through it ... and have note3 only as a fallback". The routing lives in
``tools/household_responder.py`` (``speak_target()`` reads gbt's link-status, ``speak()`` retries a
failed speaker send once on the Note3 and logs the output that actually played). The bridge's own
audio path is judged by ``checks/gbt-speaker-usage.py``; this check answers the household's own
question: did a line spoken to the room reach an output, and which one.

Readings, all from files a run leaves behind:
  * ``spatial/work/household/responder.jsonl`` — every spoken line and ack, with the ``target``
    that played it (rows older than 24 h are pruned by the writer itself).
  * ``signals/gbt-speaker-usage.json`` — the speaker path's own verdict (GREEN/RED/UNKNOWN), so a
    fallback line is told apart from a healthy speaker line without re-measuring the bridge.

Verdicts:
  GREEN    a line spoken in the window reached the speaker while the speaker path reads GREEN.
  UNKNOWN  nobody spoke in the window (no evidence either way), the speaker reading is missing or
           older than 15 min, or that reading itself is UNKNOWN (no verdict), so neither a
           speaker line nor a fallback can be judged GREEN or RED.
  RED      the voice is lost in the room: the newest outcome in the retained log is a failed
           line (``spoken-failed``/``ack-failed``), however old (it stays RED until a newer
           line plays), or the speaker path reads RED and a line in the window played only on
           the Note3 fallback, or a line fell back to the Note3 while the speaker path read
           GREEN (the fallback fired although the speaker was available).
           A quiet window with no line is UNKNOWN, never RED: silence is not a fault.

Exit codes (duty runner): 0 GREEN, 2 RED, 3 UNKNOWN. One line on stdout becomes the duty detail.
Usage: household-mouth.py [--home SITE_HOME] [--window-min 15]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

GREEN, RED, UNKNOWN = 0, 2, 3
SIGNAL = "household-mouth"
RESPONDER = Path("spatial/work/household") / "responder.jsonl"
SPEAKER = "gbt-speaker-usage"
WINDOW_S = 900.0
#: A speaker reading older than this cannot say what the bridge was doing when a line played.
READING_MAX_AGE_S = 900.0
#: How long a call may sit with no line before "no line yet" is not yet evidence of silence.
#: Measured 2026-12-31: spoken answer latency after a wake-speaker call ranged 4-585 s; four
#: answered calls replied at 354-361 s, longer than an earlier 300 s pairing window assumed.
REPLY_GRACE_S = 660.0


def _rows(path: Path, since: float, key: str = "t") -> list[dict] | None:
    """Parsed rows whose numeric ``key`` is newer than ``since``; None when unreadable.

    The responder log stamps rows in ``t``; a text-around-us row carries its clock time in
    ``epoch`` and keeps ``t`` for the HH:MM:SS text, so the caller names the stamp key.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a torn last line is another writer's business, not a verdict
        t = row.get(key)
        if isinstance(t, (int, float)) and t >= since:
            out.append(row)
    return out


def _talk_rows(home: Path, now: float) -> list[dict] | None:
    """Text-around-us rows of ``now``'s day that call Mishe, as ``{"t": epoch, "text": ...}``.

    The listener transcribes every sound, so a row alone is not a call: television and
    far-field noise fill the stream without anyone addressing Mishe (2026-12-21 22:49Z:
    "амо" / "стин" was read as talk heard and unanswered). Only a row whose text names
    Mishe counts, by the same rule the call watcher uses to wake the speaker mind.
    """
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    rows = _rows(home / "private" / "text-around-us" / f"{day}.jsonl", float("-inf"), key="epoch")
    if rows is None:
        return None
    return [{"t": float(row["epoch"]), "text": str(row["text"])}
            for row in rows
            if str(row.get("text") or "").strip() and _names_mishe(str(row["text"]))]


def _names_mishe(text: str) -> bool:
    """Whether a transcript row calls Mishe, by the call watcher's own rule.

    ``tools/household_text.names_mishe`` is what the watcher uses to decide a call, so the
    check must not hold a second opinion: an unimportable module is silent (False), which
    only keeps a quiet reading quiet, never invents talk.
    """
    path = Path(__file__).resolve().parents[1] / "tools" / "household_text.py"
    try:
        spec = importlib.util.spec_from_file_location("household_text", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except (OSError, ImportError, AttributeError):
        return False
    return bool(module.names_mishe(text))


def speaker_reading(home: Path, now: float) -> tuple[str, str, float | None]:
    """(verdict, reason, age) of the speaker path's last reading; "" when there is none.

    ``signals/NAME.json`` is the reading object (its ``value`` is the verdict word and its
    ``reason`` the cause); ``NAME.seen`` is the freshness stamp.
    """
    sig = home / "signals"
    try:
        doc = json.loads((sig / f"{SPEAKER}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", "", None
    if not isinstance(doc, dict):
        return "", "", None
    try:
        age = now - (sig / f"{SPEAKER}.seen").stat().st_mtime
    except OSError:
        age = None
    return str(doc.get("value") or ""), str(doc.get("reason") or ""), age


def _when_text(t: float, now: float) -> str:
    """Clock time when the day is today; dated otherwise, so an old line is not read as recent."""
    tm, nm = time.gmtime(t), time.gmtime(now)
    if (tm.tm_year, tm.tm_yday) == (nm.tm_year, nm.tm_yday):
        return time.strftime("%H:%MZ", tm)
    return time.strftime("%b %d %H:%MZ", tm)


def _age_text(age_s: float) -> str:
    if age_s < 5400:
        return f"{round(age_s / 60)} min ago"
    return f"{age_s / 3600:.1f} h ago"


def _reached_speaker(home: Path, heard: dict | None) -> str | None:
    """The call watcher's wake-speaker entry for this heard call, or None when it did not wake the mind.

    The watcher logs one JSON line per decision (``t`` is the row's epoch). A heard call that
    reached the speaker mind is not a broken call path: the mind decides whether to answer.
    """
    if heard is None:
        return None
    try:
        lines = (home / "spatial" / "work" / "household" / "call-watcher.log").read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines[-400:]):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("action") == "wake-speaker"
                and abs(float(row.get("t") or 0) - heard["t"]) < 0.05):
            return str(row.get("entry") or "")
    return None


def _watcher_silence(home: Path, heard: dict | None) -> dict | None:
    """The call watcher's own ``silent`` decision for this heard call, or None.

    The watcher logs one row per decision keyed by the call row's epoch (``action`` silent
    with an ``intent``). A call it judged to need no line is a decision, not a broken call
    path: 2027-01-01 14:18:48Z the room was heard, the watcher logged silent/nothing for that
    row (at 15:16:55Z, on the next chained pass) and the check would otherwise blame the path.
    """
    if heard is None:
        return None
    try:
        lines = (home / "spatial" / "work" / "household" / "call-watcher.log").read_text(
            encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines[-400:]):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (isinstance(row, dict) and row.get("action") == "silent"
                and abs(float(row.get("t") or 0) - heard["t"]) < 0.05):
            return row
    return None


def _last_line_note(last: dict | None, now: float, window_s: float,
                    heard: dict | None = None, reached: str | None = None,
                    silent: dict | None = None) -> str:
    """Why there is no line in the window, without making a quiet room look like a dead mouth.

    Quiet is UNKNOWN because nothing was spoken for the check to judge, not because the
    mouth failed; say that in the reason so a reader does not take UNKNOWN for broken.
    ``heard`` is the newest room-talk row in the window: people talking with no line spoken
    is not a quiet room -- it points at the call path between the listener and the mouth.
    """
    quiet = f"no line spoken in the last {round(window_s / 60)} min"
    if last is None:
        tail = f"{quiet} (no line in the retained log)"
    else:
        target = "the speaker" if last.get("target") == "bose" else "the Note3 fallback"
        tail = (f"{quiet} (last at {_when_text(last['t'], now)} on {target}, "
                f"{_age_text(now - last['t'])})")
        profile_why = str(last.get("profile_why") or "")
        if profile_why:
            # The in-window reading says the line's wideband profile failed; once the line ages
            # out, "quiet room, not a fault" would hide that it played on the headset profile
            # (2027-01-01 06:15Z: Bose card had no a2dp-sink profile; 06:31Z read pure quiet).
            tail += (f"; that last line carried a wideband-profile failure ({profile_why[:120]}), "
                     "so it may have played narrowband")
    if heard is None:
        return f"{tail} — quiet room, nothing to judge, not a fault"
    if reached is not None:
        age = now - heard["t"]
        if age < REPLY_GRACE_S:
            return (f"{tail} but the room was heard at {_when_text(heard['t'], now)} "
                    f"({_age_text(age)}) and the call reached the speaker mind "
                    f"(wake-speaker entry {reached}); no line yet — a reply can take several "
                    "minutes (observed up to ~10 min after a call), so not a fault yet")
        return (f"{tail} but the room was heard at {_when_text(heard['t'], now)} "
                f"({_age_text(age)}) and the call reached the speaker mind "
                f"(wake-speaker entry {reached}); no line followed after the reply window, "
                "not a call-path fault")
    if silent is not None:
        intent = str(silent.get("intent") or "nothing")
        return (f"{tail} but the room was heard at {_when_text(heard['t'], now)} "
                f"({_age_text(now - heard['t'])}) and the call watcher chose no line "
                f"(intent {intent}); a judged silence, not a call-path fault")
    return (f"{tail} but the room was heard at {_when_text(heard['t'], now)} "
            f"({_age_text(now - heard['t'])}) and nothing was spoken back: check the call "
            "path (listener to call watcher to mouth), not the room")


def lines_in(rows: list[dict]) -> list[dict]:
    """Spoken lines and acks that actually played and carry the output they played on.

    An ack row written before the speaker became the mouth (or by any older writer) has no
    ``target``: it is not a line whose output can be judged, so it neither counts nor hides
    the newest line that can (2026-12-19: a Note3 ack after the last spoken line read as
    "the newest line carries no output tag" and threw away the bose line before it).
    """
    return [r for r in rows if r.get("kind") in ("spoken", "ack") and r.get("target") in ("bose", "note3")]


def failed_lines_in(rows: list[dict]) -> list[dict]:
    """Lines the mouth tried to play but could not; they are evidence, never played lines."""
    return [r for r in rows if r.get("kind") in ("spoken-failed", "ack-failed")]


def measure(home: Path, now: float | None = None, window_s: float = WINDOW_S) -> dict:
    """One reading: what played in the window, on which output, against the speaker's own verdict.

    A line whose row carries ``profile_why`` (the mouth could not put the card on A2DP) is not
    judged GREEN even when the bridge reading is: the bridge status stays linked and flowing
    in any profile, so a narrowband line or a silent microphone would otherwise read healthy
    (2026-12-21 10:41Z). It is UNKNOWN, not RED: the route may be fine and the line audible.
    """
    now = time.time() if now is None else now
    rows = _rows(home / RESPONDER, float("-inf"))
    if rows is None:
        return {"verdict": UNKNOWN, "why": f"the responder log cannot be read: {home / RESPONDER}"}
    in_window = [r for r in rows if r["t"] >= now - window_s]
    spoken = sorted(lines_in(in_window), key=lambda r: r["t"])
    newest = spoken[-1] if spoken else None
    value, reason, age = speaker_reading(home, now)
    reading = {"speaker": value, "speaker_age": None if age is None else round(age)}
    # A failure is the newest outcome of the mouth, not a quiet room: a line that did not
    # play at 20:03 is still evidence at 20:20 after its row ages past the 15-minute window.
    # It stops being the verdict only when a newer line actually plays (or retention drops it).
    all_failed = sorted(failed_lines_in(rows), key=lambda r: r["t"])
    all_spoken = sorted(lines_in(rows), key=lambda r: r["t"])
    newest_any_failed = all_failed[-1] if all_failed else None
    newest_any_spoken = all_spoken[-1] if all_spoken else None
    if newest_any_failed is not None and (
            newest_any_spoken is None or newest_any_failed["t"] >= newest_any_spoken["t"]):
        target = newest_any_failed.get("target") or "unknown output"
        cause = str(newest_any_failed.get("note3_why") or newest_any_failed.get("bose_why") or "")
        why = (f"the newest line did not play ({newest_any_failed['kind']} on {target}, "
               f"{_when_text(newest_any_failed['t'], now)}, "
               f"{_age_text(now - newest_any_failed['t'])})")
        if cause:
            why += f": {cause[:200]}"
        reading.update(verdict=RED, why=why)
        return reading
    if newest is None:
        last = max(lines_in(rows), key=lambda r: r["t"], default=None)
        talk = _talk_rows(home, now) or []
        heard = max((r for r in talk if r["t"] >= now - window_s), key=lambda r: r["t"], default=None)
        reached = _reached_speaker(home, heard)
        silent = _watcher_silence(home, heard) if reached is None else None
        reading.update(verdict=UNKNOWN,
                       why=_last_line_note(last, now, window_s, heard, reached, silent))
        return reading
    on_bose = sum(1 for r in spoken if r["target"] == "bose")
    on_note3 = len(spoken) - on_bose
    profile_why = str(newest.get("profile_why") or "")
    reading.update(bose=on_bose, note3=on_note3)
    if age is None or age > READING_MAX_AGE_S:
        reading.update(verdict=UNKNOWN,
                       why="the speaker path has no fresh reading, so a fallback line cannot be judged")
        return reading
    if value not in ("GREEN", "RED"):
        # A fresh reading that is UNKNOWN (address/player unreadable, state UNKNOWN with value
        # null) is not a verdict that the speaker is down: calling it RED would blame a fallback
        # or speaker line on a bridge nobody could read (signal contract: missing stay UNKNOWN).
        reading.update(verdict=UNKNOWN,
                       why=f"the speaker path has no verdict ({value or 'nothing'}): {reason[:200]}")
        return reading
    if on_bose:
        if profile_why:
            reading.update(verdict=UNKNOWN,
                           why=f"{on_bose} line(s) went to the speaker but the wideband profile "
                               f"was not set ({profile_why}), so the line may have played "
                               "narrowband or the microphone may be silent: not a verdict on the route")
            return reading
        if value == "GREEN":
            reading.update(verdict=GREEN)
            return reading
        reading.update(verdict=RED,
                       why=f"{on_bose} line(s) went to the speaker but the speaker path reads "
                           f"{value or 'nothing'}: {reason[:200]}")
        return reading
    if value != "GREEN":
        reading.update(verdict=RED,
                       why=f"the voice played only on the Note3 fallback ({on_note3} line(s)); "
                           f"the speaker path reads {value or 'nothing'}: {reason[:200]}")
        return reading
    reading.update(verdict=RED,
                   why=f"{on_note3} line(s) fell back to the Note3 while the speaker path reads GREEN: "
                       "the fallback fired although the speaker was available")
    return reading


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--home", type=Path, default=None, help="site home; defaults to MISHE_SEED_HOME")
    p.add_argument("--window-min", type=float, default=WINDOW_S / 60)
    args = p.parse_args(argv)

    raw = args.home or os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFAUF_HOME")
    if not raw:
        print("UNKNOWN household-mouth: no site home", file=sys.stderr)
        return UNKNOWN
    reading = measure(Path(raw), window_s=args.window_min * 60)
    word = {GREEN: "GREEN", RED: "RED", UNKNOWN: "UNKNOWN"}[reading["verdict"]]
    detail = (reading.get("why") or
              f"{reading['bose']} line(s) on the speaker, {reading['note3']} on the Note3 fallback")
    print(f"{word} {SIGNAL}: {detail}")
    publish(Path(raw), reading, detail)
    return reading["verdict"]


def publish(home: Path, reading: dict, detail: str) -> None:
    """Record the reading as the ``household-mouth`` signal; an UNKNOWN keeps the stamp fresh.

    A quiet UNKNOWN repeats every producer run with only the age ("37 min ago") changing. The
    producer runner treats numbers as non-cause (``producers.cause_key``), but writing the bare
    ``detail`` here while the runner would write the printed ``UNKNOWN household-mouth: ...``
    line made the two writers alternate and mint two edges (and two wakes) every run. Store the
    printed line and apply the same number-blind comparison, so each cause change is one edge
    and a quiet period is silent.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from mishe_tauftauf import signal_store
    from mishe_tauftauf.producers import cause_key

    now = time.time()
    signal_store.register(home, SIGNAL, max_age=1200.0, subscribers=("senses", "speaker"), wake_on="state", now=now)
    if reading["verdict"] == UNKNOWN:
        line = f"UNKNOWN {SIGNAL}: {detail}"
        current = signal_store.recorded(home, SIGNAL)
        if (current is None or current.get("state") != signal_store.UNKNOWN
                or cause_key(line) != cause_key(str(current.get("reason") or ""))):
            signal_store.observe_unknown(home, SIGNAL, now=now, source="checks/household-mouth.py",
                                         reason=line)
        signal_store.refresh(home, SIGNAL, now=now)
    else:
        value = "GREEN" if reading["verdict"] == GREEN else "RED"
        signal_store.observe(home, SIGNAL, value, now=now, source="checks/household-mouth.py",
                             reason="" if value == "GREEN" else detail)


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""House prediction log: forecasts about the house, written BEFORE the hour happens, scored after.

Reads the hourly feature store (features/house-hourly.jsonl, tools/household_features.py) and keeps
two plain baselines that every later net must beat:

  persist  the last complete hour's value ("nothing changes")
  how      the median of the same hour of the week (hour-of-day while there are <3 weeks of history)
  damp     the first net: persist + a*(how - persist), a least-squares pull fitted on the last 168 pairs and
           clipped to 0..1. It is judged against the BETTER baseline on the hours where all three forecast;
           it counts only with MIN_PAIRS such hours. A net that cannot forecast an hour never blocks the baselines.

Every verdict carries a paired 95% CI from a day-clustered bootstrap (UTC date clusters, BOOT_DRAWS draws,
BOOT_SEED). "beats"/"loses" is said only when the edge is >=5% AND the CI excludes 0 and MIN_DAYS distinct
days exist; a >=5% edge whose CI crosses 0 is "not robust". The score row carries `edge` and `ci`.

Each run (hour c = the current UTC hour) writes, for every target, net and horizon h in {1, 24},
one forecast for the hour that starts at c + h hours: strictly in the future, built only from complete
hours before c. Later runs score a forecast when that hour's row reaches the store.

Files (SITE/features/):
  predictions.jsonl         append-only; every line carries `prev`, the sha256 of the previous line, so
                            an edited or removed line is detected (`chain` in the score file)
  predictions.state.json    derived: pending forecasts, last target per series, running aggregates;
                            rebuildable from the log
  predictions-score.json    derived: the scoreboard the house view prints (live, and a walk-forward replay)

Label hypotheses (SITE/analysis/text-around-us-labels.jsonl, written by text_around_us.record_labels):
  Each house label (category + room, from a spoken statement about the house or a device) is scored as a
  held-out prediction: for every hour it was said, did the room's camera motion that hour beat the
  room's median hour (the map's own crude presence proxy)? The prior is the share of such hours over
  all held-out hours, so a category that says nothing scores its base rate. A label is `kept` when its
  lower Wilson bound beats the prior, `dropped` when its upper bound is under it, else `open`; under
  MIN_LABEL_HOURS it is `thin`. Labels are never fed to a forecast: they are hypotheses, scored only.
  Each hour is scored once per label, so a repeated sentence does not count twice.

Rules: a forecast is never made from missing data; an hour with no observation is `unobserved`, never an
error of zero; the replay is retrospective and labelled so, it is not evidence of live skill; the log is
never rewritten. Units are rooms and devices, never people.

usage: house_predict.py --site SITE [--now EPOCH]
Exit codes (duty runner): 0 fresh, 4 UNKNOWN (no feature store, or its newest hour is over 4 h old:
no forecast was made), 1 crash. One JSON line on stdout becomes the duty detail.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import os
import random
import statistics
import sys
import time
from pathlib import Path

HOUR = 3600
HORIZONS = (1, 24)
NETS = ("persist", "how", "damp")
BASELINES = ("persist", "how")
FIT_PAIRS = 168                     # damp: its coefficient is fitted on the last 168 walk-forward pairs
STALE_S = 4 * HOUR
UNOBSERVED_AFTER_S = 6 * HOUR
MIN_PAIRS = 24
BOOT_DRAWS = 2000                    # day-clustered paired bootstrap draws for a verdict CI
BOOT_SEED = 7
MIN_DAYS = 3                         # fewer distinct UTC days than this: no CI, verdict is UNKNOWN
DAY = 86400
MIN_LABEL_HOURS = 8                  # a label with fewer held-out hours is `thin`, not scored
LABELS_NAME = Path("analysis") / "text-around-us-labels.jsonl"
HOW_KEEP = 8
RECENT = 48
SURPRISE_Z = 3.0
DIM_LUMA = 20.0  # mirrors household_features.DIM_LUMA: below this mean luma motion is unmeasurable (sensor floor)

TARGETS = {   # slug -> (label, section, room, field)
    "lr_light": ("living-room light", "camera", "living room", "luma_mean"),
    "lr_motion": ("living-room motion", "camera", "living room", "motion"),
    "br_light": ("bedroom light", "camera", "bedroom", "luma_mean"),
    "br_motion": ("bedroom motion", "camera", "bedroom", "motion"),
    "lr_sound": ("living-room sound level", "audio", "livingroom", "rms_p50"),
    "lr_loud": ("living-room loud moments", "audio", "livingroom", "rms_p90"),
    "lr_quiet": ("living-room quiet share", "audio", "livingroom", "silent_frac"),
}


def finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 % interval for a share, so a few lucky hours do not read as a kept hypothesis."""
    if n <= 0:
        return 0.0, 1.0
    p = hits / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def load_labels(path: Path) -> list[dict]:
    """Stored label rows (no sentences). A torn or malformed line is skipped, never repaired."""
    rows = []
    if not path.is_file():
        return rows
    with open(path, "rb") as fh:
        for raw in fh:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and finite(row.get("epoch")) and row.get("kind") in ("house", "hint"):
                rows.append(row)
    return rows


def _motion_usable(feat):
    """A camera motion number the target series may learn from. Pre-fix store rows
    (no ``dim_pairs`` key) whose every usable frame is under DIM_LUMA rest entirely
    on sensor-floor pairs where motion is unmeasurable, so they are unobserved,
    not still. Rows with the key were written by the fixed producer, whose motion
    already excludes dim pairs. Mirrors map_priors._room_series."""
    if not isinstance(feat, dict) or not finite(feat.get("motion")):
        return False
    if "dim_pairs" in feat:
        return True
    lmax = feat.get("luma_max")
    return not (finite(lmax) and lmax < DIM_LUMA)


def score_labels(labels: list[dict], rows: dict) -> dict:
    """Score each house label against the camera hour it was said in (held-out prediction).

    `rows` is the hourly feature store. The outcome for one (label, hour) is whether that room's
    camera motion beat the room's median hour over the store. A label with no room is scored against
    the house median motion. Hours with no camera row or no motion are unobserved, not misses.
    """
    if not rows:
        return {}
    motion = {}
    for t, r in rows.items():
        cam = r.get("camera") if isinstance(r.get("camera"), dict) else {}
        for room, feat in cam.items():
            if _motion_usable(feat):
                motion.setdefault(room, {})[t] = float(feat["motion"])
        allv = [float(f["motion"]) for f in cam.values() if _motion_usable(f)]
        if allv:
            motion.setdefault("house", {})[t] = statistics.median(allv)
    medians = {k: statistics.median(v.values()) for k, v in motion.items() if v}
    out = {}
    for lab in labels:
        if lab["kind"] != "house":
            continue
        key = f"{lab['category']}|{lab.get('room') or 'house'}"
        room = lab.get("room") or "house"
        hour = hour_start(float(lab["epoch"]))
        got = motion.get(room, {}).get(hour)
        if got is None or room not in medians:
            out.setdefault(key, {"hits": 0, "n": 0, "unobserved": 0})["unobserved"] += 1
            continue
        entry = out.setdefault(key, {"hits": 0, "n": 0, "unobserved": 0, "hours": []})
        if hour in entry["hours"]:          # one hour counts once per label
            continue
        entry["hours"].append(hour)
        entry["n"] += 1
        entry["hits"] += 1 if got > medians[room] else 0
    scored_hours = sum(e["n"] for e in out.values())
    scored_hits = sum(e["hits"] for e in out.values())
    prior = scored_hits / scored_hours if scored_hours else None
    for key, e in out.items():
        e.pop("hours", None)
        if e["n"] < MIN_LABEL_HOURS:
            e["status"] = "thin"
            continue
        lo, hi = wilson(e["hits"], e["n"])
        e["interval95"] = [round(lo, 3), round(hi, 3)]
        e["rate"] = round(e["hits"] / e["n"], 3)
        if prior is not None and lo > prior:
            e["status"] = "kept"
        elif prior is not None and hi < prior:
            e["status"] = "dropped"
        else:
            e["status"] = "open"
    return {"prior": None if prior is None else round(prior, 3), "labels": dict(sorted(out.items()))}


def hour_start(t: float) -> int:
    return int(t // HOUR) * HOUR


def value_of(row: dict, slug: str):
    """The target's number in one store row, or None. Absence stays absence."""
    _, section, room, field = TARGETS[slug]
    block = row.get(section)
    feat = block.get(room) if isinstance(block, dict) else None
    if not isinstance(feat, dict):
        return None
    if field == "motion" and not _motion_usable(feat):
        return None
    if field == "silent_frac":
        status, n = feat.get("status"), feat.get("n")
        if isinstance(status, dict) and finite(n) and n > 0 and finite(status.get("SILENT_OR_DROPPED", 0)):
            return status.get("SILENT_OR_DROPPED", 0) / n
        return None
    v = feat.get(field)
    return float(v) if finite(v) else None

def load_store(path: Path):
    """Store rows by hour. Torn or malformed lines are skipped (the features tool counts them)."""
    rows = {}
    if not path.is_file():
        return rows
    with open(path, "rb") as fh:
        for raw in fh:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict) and finite(row.get("t")):
                rows[int(row["t"])] = row
    return rows


class Series:
    """One target's values by hour, with bisect lookups for the hour-of-week median."""

    def __init__(self, values: dict):
        self.values = values
        self.by_hw, self.by_hod = {}, {}
        for t in sorted(values):
            g = time.gmtime(t)
            self.by_hw.setdefault((g.tm_wday, g.tm_hour), []).append(t)
            self.by_hod.setdefault(g.tm_hour, []).append(t)

    def _median(self, times, c):
        k = bisect.bisect_left(times, c)                  # only hours strictly before c
        picked = times[max(0, k - HOW_KEEP):k]
        if len(picked) < 3:
            return None, len(picked)
        return statistics.median(self.values[t] for t in picked), len(picked)

    def _how(self, target_t: int, c: int):
        """(value, basis) of the same-hour baseline for target_t, using only hours before c. None: too little history."""
        g = time.gmtime(target_t)
        v, n = self._median(self.by_hw.get((g.tm_wday, g.tm_hour), []), c)
        if v is not None:
            return v, f"hour-of-week n={n}"
        v, n = self._median(self.by_hod.get(g.tm_hour, []), c)
        if v is not None:
            return v, f"hour-of-day n={n}"
        return None

    def _damp_coef(self, c: int, h: int):
        """Least-squares a for damped persistence, from the last FIT_PAIRS origins whose target is observed before c.
        Origin u forecasts u+h as persist_u + a*(how_u - persist_u), with how_u built from hours before u only."""
        num = den = 0.0
        pairs = 0
        for j in range(1, FIT_PAIRS + 1):
            target = c - j * HOUR
            u = target - h * HOUR
            y, p = self.values.get(target), self.values.get(u - HOUR)
            if y is None or p is None:
                continue
            s = self._how(target, u)
            if s is None:
                continue
            d, e = s[0] - p, y - p
            num += d * e
            den += d * d
            pairs += 1
        if pairs < MIN_PAIRS or den <= 0:
            return None
        return min(1.0, max(0.0, num / den))

    def forecast(self, net: str, c: int, h: int):
        """(value, basis) for the hour starting at c + h hours, from complete hours before c. None: no forecast."""
        target_t = c + h * HOUR
        if net == "persist":
            v = self.values.get(c - HOUR)
            return (v, "last hour") if v is not None else None
        if net == "how":
            return self._how(target_t, c)
        # damp: last value + a * (same-hour baseline - last value)
        p = self.values.get(c - HOUR)
        s = self._how(target_t, c)
        a = self._damp_coef(c, h) if p is not None and s is not None else None
        if a is None:
            return None
        return p + a * (s[0] - p), f"damped a={a:.2f}"


def sha(line: bytes) -> str:
    return hashlib.sha256(line).hexdigest()


def log_tail_hash(path: Path) -> str:
    if not path.is_file() or path.stat().st_size == 0:
        return ""
    with open(path, "rb") as fh:
        fh.seek(max(0, path.stat().st_size - 65536))
        lines = [ln for ln in fh.read().split(b"\n") if ln.strip()]
    return sha(lines[-1]) if lines else ""


def append_log(path: Path, records: list) -> None:
    prev = log_tail_hash(path)
    out = []
    for rec in records:
        rec = dict(rec, prev=prev)
        line = json.dumps(rec, sort_keys=True, separators=(",", ":")).encode()
        prev = sha(line)
        out.append(line)
    if out:
        with open(path, "ab") as fh:
            fh.write(b"\n".join(out) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())


def verify_chain(path: Path) -> dict:
    """Stream the log and check every `prev`. {"state": "ok"|"broken"|"unknown", "lines": n, "bad_line": k}."""
    if not path.is_file():
        return {"state": "unknown", "lines": 0, "reason": "no log yet"}
    prev, n = "", 0
    with open(path, "rb") as fh:
        for raw in fh:
            raw = raw.rstrip(b"\n")
            if not raw.strip():
                continue
            n += 1
            try:
                rec = json.loads(raw)
            except ValueError:
                return {"state": "broken", "lines": n, "bad_line": n, "reason": "not JSON"}
            if not isinstance(rec, dict) or rec.get("prev") != prev:
                return {"state": "broken", "lines": n, "bad_line": n, "reason": "previous-line hash differs"}
            prev = sha(raw)
    return {"state": "ok", "lines": n}


def fresh_state() -> dict:
    return {"v": 2, "last": {}, "pending": {}, "agg": {}, "surprises": [],
            "counts": {"forecasts": 0, "scored": 0, "unobserved": 0}, "first_live": None}


def agg_slot(state: dict, slug: str, h: int) -> dict:
    """Per target and horizon. `pair` is the baselines' pair (persist and how present); `tri` is the hours where
    every net forecast, so a net's edge is measured on the same hours as the better baseline. Old state slots that
    lack a net (written before it existed) get it here, so a new net never blocks the baselines."""
    slot = state["agg"].setdefault(f"{slug}|{h}", {"nets": {}, "pair": {"n": 0, "abs": {}}, "recent": []})
    tri = slot.setdefault("tri", {"n": 0, "abs": {}})
    slot["pair"].setdefault("days", {})
    tri.setdefault("days", {})
    for n in NETS:
        slot["nets"].setdefault(n, {"n": 0, "abs": 0.0})
        slot["pair"]["abs"].setdefault(n, 0.0)
        tri["abs"].setdefault(n, 0.0)
    return slot


def _day_add(days: dict, t: float, errs: dict, nets: tuple) -> None:
    """Fold one scored hour's paired errors into its UTC day cluster (the unit the CI resamples)."""
    d = days.setdefault(str(int(t // DAY)), {"n": 0, **{n: 0.0 for n in nets}})
    d["n"] += 1
    for n in nets:
        d[n] += errs[n]


def apply_scored(state: dict, scored: list) -> None:
    """Fold scored outcomes (dicts with net, slug, h, t, abs_err, forecast, obs) into the aggregates."""
    groups = {}
    for s in scored:
        slot = agg_slot(state, s["slug"], s["h"])
        net = slot["nets"][s["net"]]          # agg_slot guarantees the key
        if s["net"] == "how" and net["n"] >= MIN_PAIRS and net["abs"] > 0:
            z = s["abs_err"] / (net["abs"] / net["n"])
            if z >= SURPRISE_Z:
                state["surprises"].append({"t": s["t"], "slug": s["slug"], "h": s["h"], "obs": s["obs"],
                                           "forecast": s["forecast"], "z": round(z, 1)})
                state["surprises"] = state["surprises"][-30:]
        net["n"] += 1
        net["abs"] += s["abs_err"]
        groups.setdefault((s["slug"], s["h"], s["t"]), {})[s["net"]] = s["abs_err"]
    for (slug, h, t), errs in sorted(groups.items()):
        if all(n in errs for n in BASELINES):
            slot = agg_slot(state, slug, h)
            slot["pair"]["n"] += 1
            for n in BASELINES:
                slot["pair"]["abs"][n] += errs[n]
            _day_add(slot["pair"]["days"], t, errs, BASELINES)
            slot["recent"] = (slot["recent"] + [[t, {n: round(errs[n], 4) for n in errs}]])[-RECENT:]
        if all(n in errs for n in NETS):
            slot = agg_slot(state, slug, h)
            slot["tri"]["n"] += 1
            for n in NETS:
                slot["tri"]["abs"][n] += errs[n]
            _day_add(slot["tri"]["days"], t, errs, NETS)
        state["counts"]["scored"] += len(errs)


def rebuild_state(log: Path) -> dict:
    """Derive the state from the log alone (used when the state file is lost)."""
    state = fresh_state()
    forecasts, outcomes = {}, {}
    if log.is_file():
        with open(log, "rb") as fh:
            for raw in fh:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                if rec.get("k") == "forecast":
                    forecasts[rec["id"]] = rec
                elif rec.get("k") == "outcome":
                    outcomes[rec["id"]] = rec
    scored = []
    for fid, rec in sorted(forecasts.items(), key=lambda kv: (kv[1]["t"], kv[0])):
        key = f"{rec['net']}|{rec['slug']}|{rec['h']}"
        state["last"][key] = max(state["last"].get(key, 0), rec["t"])
        state["counts"]["forecasts"] += 1
        state["first_live"] = min(state["first_live"] or rec["made"], rec["made"])
        out = outcomes.get(fid)
        if out is None:
            state["pending"][fid] = {k: rec[k] for k in ("t", "net", "slug", "h", "v", "made")}
        elif out.get("state") == "scored":
            scored.append({"net": rec["net"], "slug": rec["slug"], "h": rec["h"], "t": rec["t"],
                           "abs_err": abs(out["err"]), "forecast": rec["v"], "obs": out["obs"]})
        else:
            state["counts"]["unobserved"] += 1
    apply_scored(state, scored)
    return state


def load_state(path: Path, log: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
        if isinstance(doc, dict) and doc.get("v") == 2 and isinstance(doc.get("pending"), dict):
            return doc
    except (OSError, ValueError):
        pass
    return rebuild_state(log)


def table_row(slot: dict) -> dict:
    p = slot["pair"]
    row = {"n": p["n"], "mae": {n: (p["abs"][n] / p["n"] if p["n"] else None) for n in BASELINES}}
    row["verdict"] = verdict(row, p.get("days"))
    t = slot.get("tri", {"n": 0, "abs": {}})
    row["damp"] = net_row(t["n"], {n: (t["abs"][n] / t["n"] if t["n"] else None) for n in NETS}, t.get("days"))
    return row


def _bootstrap_ci(days: dict | None, nets: tuple, edge_fn) -> list[float] | None:
    """95% CI of a paired edge by resampling UTC days with replacement (BOOT_DRAWS draws, BOOT_SEED).
    Each day is one cluster carrying that day's per-net absolute-error sums; the edge is a ratio of
    pooled sums, so the pair count cancels and the cluster is the minimum dependence unit for
    autocorrelated hourly errors. None when fewer than MIN_DAYS days exist or almost every draw is
    degenerate (a zero denominator)."""
    clusters = [tuple(float(d[n]) for n in nets) for d in (days or {}).values() if d.get("n")]
    if len(clusters) < MIN_DAYS:
        return None
    rng = random.Random(BOOT_SEED)
    out = []
    k = len(clusters)
    for _ in range(BOOT_DRAWS):
        sums = [0.0] * len(nets)
        for _ in range(k):
            c = clusters[rng.randrange(k)]
            for j in range(len(sums)):
                sums[j] += c[j]
        e = edge_fn(sums)
        if e is not None and math.isfinite(e):
            out.append(e)
    if len(out) < BOOT_DRAWS * 9 // 10:
        return None
    out.sort()
    return [out[int(0.025 * (len(out) - 1))], out[int(0.975 * (len(out) - 1))]]


def _baseline_edge(sums) -> float | None:
    persist, how = sums
    return None if persist <= 0 else 1 - how / persist


def _damped_edge(sums) -> float | None:
    persist, how, damp = sums
    better = min(persist, how)
    return None if better <= 0 else 1 - damp / better


def _robust(edge: float, ci: list[float] | None) -> bool:
    """A practical edge (>=5%) counts as a win only when the 95% day-clustered CI lies on its side of 0."""
    if ci is None or abs(edge) < 0.05:
        return False
    return ci[0] > 0 if edge > 0 else ci[1] < 0


def net_row(n: int, mae: dict, days: dict | None = None) -> dict:
    """The damped net against the better baseline on the same hours. Counts only with MIN_PAIRS such hours,
    and calls it a win only when the edge is >=5% AND the day-clustered 95% CI excludes 0."""
    row = {"n": n, "mae": mae, "edge": None, "ci": None}
    better = min(mae["persist"], mae["how"]) if n and mae["persist"] is not None and mae["how"] is not None else None
    if n < MIN_PAIRS or mae.get("damp") is None or better is None:
        row["verdict"] = f"too few ({n}/{MIN_PAIRS})"
        return row
    clusters = [d for d in (days or {}).values() if d.get("n")]
    if len(clusters) < MIN_DAYS:
        row["verdict"] = f"too few days ({len(clusters)}/{MIN_DAYS})"
        return row
    if better == 0:
        row["verdict"] = "no difference"
        return row
    edge = 1 - mae["damp"] / better
    row["edge"] = round(edge, 3)
    ci = _bootstrap_ci(days, NETS, _damped_edge)
    row["ci"] = None if ci is None else [round(ci[0], 3), round(ci[1], 3)]
    if edge >= 0.05:
        row["verdict"] = "damped beats the better baseline" if _robust(edge, ci) else "not robust"
    elif edge <= -0.05:
        row["verdict"] = "damped loses to the better baseline" if _robust(edge, ci) else "not robust"
    else:
        row["verdict"] = "no difference"
    return row


def verdict(row: dict, days: dict | None = None) -> str:
    n, m = row["n"], row["mae"]
    if n < MIN_PAIRS or m["persist"] is None or m["how"] is None:
        return f"too few ({n}/{MIN_PAIRS})"
    if m["persist"] == 0 and m["how"] == 0:
        return "no difference"
    edge = 1 - m["how"] / m["persist"] if m["persist"] > 0 else None
    if edge is None:
        return "last value wins"
    row["edge"] = round(edge, 3)
    clusters = [d for d in (days or {}).values() if d.get("n")]
    if len(clusters) < MIN_DAYS:
        row["ci"] = None
        return f"too few days ({len(clusters)}/{MIN_DAYS})"
    ci = _bootstrap_ci(days, BASELINES, _baseline_edge)
    row["ci"] = None if ci is None else [round(ci[0], 3), round(ci[1], 3)]
    if edge >= 0.05:
        return "same-hour beats last-value" if _robust(edge, ci) else "not robust"
    if edge <= -0.05:
        return "last-value beats same-hour" if _robust(edge, ci) else "not robust"
    return "no difference"


def replay(series: dict, hours: list, days: int = 14) -> dict:
    """Walk-forward replay over the retained store: what each baseline would have said, using only earlier
    hours. Retrospective, so it says nothing about live skill; it only gives the first scoreboard."""
    out = {}
    if not hours:
        return out
    lo = max(hours) - days * 24 * HOUR
    for slug, s in series.items():
        for h in HORIZONS:
            n, sums, pdays = 0, {k: 0.0 for k in BASELINES}, {}
            tn, tsums, tdays = 0, {k: 0.0 for k in NETS}, {}
            for t in sorted(s.values):
                if t < lo:
                    continue
                c = t - h * HOUR
                f = {net: s.forecast(net, c, h) for net in NETS}
                if all(f[net] is not None for net in BASELINES):
                    errs = {net: abs(f[net][0] - s.values[t]) for net in BASELINES}
                    n += 1
                    for net in BASELINES:
                        sums[net] += errs[net]
                    _day_add(pdays, t, errs, BASELINES)
                if all(v is not None for v in f.values()):
                    errs = {net: abs(f[net][0] - s.values[t]) for net in NETS}
                    tn += 1
                    for net in NETS:
                        tsums[net] += errs[net]
                    _day_add(tdays, t, errs, NETS)
            row = {"n": n, "mae": {net: (sums[net] / n if n else None) for net in BASELINES}}
            row["verdict"] = verdict(row, pdays)
            row["damp"] = net_row(tn, {net: (tsums[net] / tn if tn else None) for net in NETS}, tdays)
            out[f"{slug}|{h}"] = row
    return out


def run(site: Path, now: float) -> tuple[int, dict]:
    fdir = site / "features"
    store = fdir / "house-hourly.jsonl"
    detail = {"forecasts": 0, "scored": 0, "unobserved": 0}
    rows = load_store(store)
    if not rows:
        detail["reason"] = f"no feature store rows at {store}"
        return 4, detail
    log, state_path, score_path = fdir / "predictions.jsonl", fdir / "predictions.state.json", fdir / "predictions-score.json"
    state = load_state(state_path, log)
    c = hour_start(now)
    series = {slug: Series({t: v for t, r in rows.items() if (v := value_of(r, slug)) is not None}) for slug in TARGETS}
    records, scored = [], []
    for fid, p in sorted(state["pending"].items(), key=lambda kv: (kv[1]["t"], kv[0])):
        row = rows.get(p["t"])
        obs = value_of(row, p["slug"]) if row else None
        if obs is not None:
            err = p["v"] - obs
            records.append({"k": "outcome", "id": fid, "state": "scored", "obs": obs, "err": err, "at": int(now),
                            "net": p["net"], "slug": p["slug"], "h": p["h"], "t": p["t"]})
            scored.append({"net": p["net"], "slug": p["slug"], "h": p["h"], "t": p["t"], "abs_err": abs(err),
                           "forecast": p["v"], "obs": obs})
        elif row is not None or now > p["t"] + UNOBSERVED_AFTER_S:
            records.append({"k": "outcome", "id": fid, "state": "unobserved", "at": int(now),
                            "reason": "hour has no value for this target" if row is not None else "no store row for the hour",
                            "net": p["net"], "slug": p["slug"], "h": p["h"], "t": p["t"]})
    stale = max(rows) < c - STALE_S
    forecasts = []
    if not stale:
        for h in HORIZONS:
            target_t = c + h * HOUR
            for slug in TARGETS:
                for net in NETS:
                    key = f"{net}|{slug}|{h}"
                    if state["last"].get(key, 0) >= target_t:
                        continue
                    got = series[slug].forecast(net, c, h)
                    if got is None:
                        continue
                    fid = f"{net}|{slug}|{h}|{target_t}"
                    forecasts.append({"k": "forecast", "id": fid, "mode": "live", "made": int(now), "t": target_t,
                                      "net": net, "slug": slug, "h": h, "v": got[0], "basis": got[1]})
    append_log(log, records + forecasts)               # one write: nothing is scored or forecast without a log line
    for r in records:
        state["pending"].pop(r["id"])
        if r["state"] == "unobserved":
            state["counts"]["unobserved"] += 1
    apply_scored(state, scored)
    for f in forecasts:
        state["pending"][f["id"]] = {k: f[k] for k in ("t", "net", "slug", "h", "v", "made")}
        state["last"][f"{f['net']}|{f['slug']}|{f['h']}"] = f["t"]
        state["counts"]["forecasts"] += 1
        state["first_live"] = state["first_live"] or f["made"]
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True))
    os.replace(tmp, state_path)
    nxt = {}
    for fid, p in state["pending"].items():
        if p["t"] in (c + HOUR, c + 24 * HOUR):
            nxt.setdefault(p["slug"], {}).setdefault(str(p["h"]), {})[p["net"]] = p["v"]
    label_rows = load_labels(site / LABELS_NAME)
    label_score = score_labels(label_rows, rows)
    score = {"v": 1, "generated": int(now), "store": {"first": min(rows), "last": max(rows), "hours": len(rows)},
             "stale": stale, "counts": state["counts"], "first_live": state["first_live"],
             "chain": verify_chain(log), "targets": {k: v[0] for k, v in TARGETS.items()},
             "live": {k: table_row(v) for k, v in sorted(state["agg"].items())},
             "replay": replay(series, sorted(rows)), "surprises": state["surprises"][-10:],
             "next": nxt, "pending": len(state["pending"]), "labels": label_score}
    tmp = score_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(score, sort_keys=True))
    os.replace(tmp, score_path)
    detail.update(labels=len(label_rows),
                  labels_kept=sorted(k for k, v in label_score.get("labels", {}).items() if v["status"] == "kept"),
                  forecasts=len(forecasts), scored=len(scored),
                  unobserved=sum(1 for r in records if r["state"] == "unobserved"), pending=len(state["pending"]),
                  chain=score["chain"]["state"], last_hour=time.strftime("%Y-%m-%dT%H:00Z", time.gmtime(max(rows))))
    if stale:
        newest = time.strftime("%Y-%m-%dT%H:00Z", time.gmtime(max(rows)))
        behind = int((c - max(rows)) // HOUR)
        detail["reason"] = (f"newest store hour {newest} is {behind} h behind {time.strftime('%Y-%m-%dT%H:00Z', time.gmtime(c))}: "
                            "no forecast was made (a host outage and a stopped features producer both leave this gap)")
        return 4, detail
    return 0, detail


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--now", type=float, default=None, help="epoch seconds (tests)")
    args = parser.parse_args(argv)
    code, detail = run(args.site, args.now if args.now is not None else time.time())
    print(json.dumps(detail, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Room fingerprint from the Redmi10 Wi-Fi RSSI: nearest labelled room, honest numbers.

Usage: python3 -I tools/rssi_fingerprint.py --site SITE [--now ISO]

Inputs (read-only, under SITE/senses/map):
  label-rssi-vectors.json  labelled moments with phone_to_ap.rssi_median_dbm
  rssi-table.json          live vector; its redmi10 rssi and generated_at

Output (overwritten each run): senses/map/rssi-fingerprint.json, also printed.

Rules:
  - One feature only: the Redmi10 phone-to-AP RSSI. The router-station RSSI is
    UNKNOWN for every labelled moment, so it cannot be fitted yet.
  - Only moments naming a room count (living_room, hallway, bedroom, balcony,
    wardrobe, kitchen_stall). "unknown" and "nobody" are not training rooms.
  - Live vector is UNKNOWN when generated_at is older than STALE_S, or when the
    redmi10 age is older than STALE_S. Stale is never a guess.
  - Nearest = smallest |dBm difference|. A tie across rooms is reported as a tie.
  - Leave-one-out accuracy: each labelled moment is predicted from the others.
    Compared with the majority-room baseline, because n is small.
  - Confidence is the LOO accuracy, capped by n. It is never raised above that.
"""
import datetime
import importlib.util
import json
import math
import os
import sys
from pathlib import Path

# Parsing lives in the named adapter tools/rssi_text.py (listed in parsing-policy.json).
_spec = importlib.util.spec_from_file_location("rssi_text", Path(__file__).with_name("rssi_text.py"))
rt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rt)
parse_iso = rt.parse_iso

ROOMS = {"living_room", "hallway", "bedroom", "balcony", "wardrobe", "kitchen_stall"}
STALE_S = 180
# A phone clock offset this large is not a usable correction; rssi_table.py uses the same bound.
MAX_PHONE_LAG_S = 600


def load_moments(path):
    doc = rt.read_json(path)
    out = []
    for m in doc.get("moments", []):
        room = m.get("room")
        dbm = (m.get("phone_to_ap") or {}).get("rssi_median_dbm")
        if room not in ROOMS or not isinstance(dbm, (int, float)) or isinstance(dbm, bool):
            continue
        out.append({"who": m.get("who"), "room": room, "dbm": float(dbm),
                    "label_utc": m.get("label_utc")})
    return out


def _age_text(age_s):
    """Age in the map's bands (tools/map_tiles.py ``_age_text``), matching
    rssi_table.py: seconds under two minutes, minutes under two hours, hours
    under 48 h, days beyond. Raw seconds for a multi-hour stall are unreadable
    on the pane."""
    if age_s < 120:
        return "%d s" % age_s
    if age_s < 7200:
        return "%d min" % (age_s // 60)
    if age_s < 48 * 3600:
        return "%d h" % (age_s // 3600)
    return "%.1fd" % (age_s / 86400)


def live_vector(path, now):
    """Newest Redmi10 RSSI, judged on the phone's real age rather than its skewed stamp.

    rssi_table.py has already measured the phone clock lag (host write time minus
    the newest phone stamp, about 152 s on 2026-11-29). Judging the raw stamp age
    against STALE_S alone would call a live vector stale once the offset plus
    processing time crossed 180 s. Without a usable lag, freshness is UNKNOWN.
    The raw age stays in the result beside the corrected age and the lag.
    """
    unknown = {"state": "UNKNOWN", "dbm": None}
    try:
        doc = rt.read_json(path)
    except (OSError, ValueError):
        return dict(unknown, reason="rssi-table.json missing or unreadable")
    gen = doc.get("generated_at")
    try:
        gen_t = parse_iso(gen)
    except (TypeError, ValueError):
        return dict(unknown, reason="rssi-table.json has no usable generated_at")
    age_gen = (now - gen_t).total_seconds()
    phone = next((v for v in doc.get("vantages", []) if v.get("vantage") == "redmi10"), None)
    rssi = phone.get("rssi") if phone is not None else None
    if phone is not None and rssi == "UNAVAILABLE":
        # rssi_table.py writes this when the phone's own newest row reports it
        # disconnected: the vector exists and was read, but there is no dBm value.
        # Calling it "no redmi10 rssi" would blame the table for a phone-side fact.
        return dict(unknown, reason="redmi10 rssi unavailable: %s"
                    % (phone.get("reason") or "no reason given"), rssi_age_s=phone.get("rssi_age_s"))
    if phone is not None and rssi == "UNKNOWN":
        # rssi_table.py writes a known-stale vector as rssi "UNKNOWN" with its reason;
        # that is not the same as having no redmi10 vantage at all.
        return dict(unknown, reason="redmi10 rssi stale: %s"
                    % (phone.get("reason") or "no reason given"), rssi_age_s=phone.get("rssi_age_s"))
    if phone is None or not isinstance(rssi, (int, float)) or isinstance(rssi, bool):
        return dict(unknown, reason="no redmi10 rssi in rssi-table.json")

    age_rssi = phone.get("rssi_age_s")
    lag = phone.get("phone_stamp_lag_s")
    if (not isinstance(age_rssi, (int, float)) or isinstance(age_rssi, bool)
            or not math.isfinite(age_rssi)
            or not isinstance(lag, (int, float)) or isinstance(lag, bool)
            or not math.isfinite(lag) or lag < 0 or lag > MAX_PHONE_LAG_S):
        return dict(unknown, reason="rssi age or phone clock lag unreadable; freshness not judged")
    effective = round(age_rssi - lag, 1)
    if age_gen > STALE_S or age_gen < -60 or effective > STALE_S or effective < -60:
        return dict(unknown, reason="stale: table %s old, rssi %s old after %.0f s phone clock lag (limit %d s)"
                    % (_age_text(age_gen), _age_text(effective), lag, STALE_S), dbm=float(phone["rssi"]))
    return {"state": "fresh", "dbm": float(phone["rssi"]), "generated_at": gen,
            "rssi_age_s": age_rssi, "phone_stamp_lag_s": lag, "effective_age_s": effective}


def nearest(dbm, train):
    """Return (room or None for a tie, best distance, rooms tied at that distance)."""
    best = min(abs(dbm - t["dbm"]) for t in train)
    rooms = sorted({t["room"] for t in train if abs(dbm - t["dbm"]) == best})
    return (rooms[0] if len(rooms) == 1 else None), best, rooms


def loo(moments):
    hits = 0
    majority_hits = 0
    rows = []
    for i, m in enumerate(moments):
        rest = moments[:i] + moments[i + 1:]
        if not rest:
            continue
        pred, dist, tied = nearest(m["dbm"], rest)
        correct = pred == m["room"]
        hits += int(correct)
        counts = {}
        for r in rest:
            counts[r["room"]] = counts.get(r["room"], 0) + 1
        top = max(counts.values())
        leaders = sorted(room for room, n in counts.items() if n == top)
        # A tie gets no credit for the fingerprint. A majority guess that cannot pick
        # between k tied leaders is right with expected probability 1/k, so the baseline
        # gets that fraction rather than a full hit (a full hit inflates the baseline
        # and understates the fingerprint's margin over it).
        majority_credit = (1 / len(leaders)) if m["room"] in leaders else 0.0
        majority_hits += majority_credit
        rows.append({"who": m["who"], "room": m["room"], "dbm": m["dbm"],
                     "predicted": pred, "tied": tied if pred is None else None,
                     "correct": correct, "majority_correct": m["room"] in leaders,
                     "majority_credit": round(majority_credit, 3)})
    n = len(rows)
    return {"n": n, "correct": hits,
            "accuracy": round(hits / n, 2) if n else None,
            "majority_baseline_accuracy": round(majority_hits / n, 2) if n else None,
            "rows": rows}


def all_equal_labels(moments):
    """The one dBm shared by every label, or None when labels differ or are thin.

    Nearest-neighbour scoring cannot separate rooms when all labelled moments
    carry the same value. Reporting that fact keeps a 0/n score from reading as
    a test that failed on distinguishable rooms.
    """
    dbms = [m.get("dbm") for m in moments]
    if len(dbms) < 2 or any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in dbms):
        return None
    if max(dbms) != min(dbms):
        return None
    return float(dbms[0])


def main(argv=None):
    a = rt.parse_cli(argv, "RSSI room fingerprint for one site.")
    site = os.path.abspath(a.site)
    mapdir = os.path.join(site, "senses", "map")
    now = parse_iso(a.now) if a.now else datetime.datetime.now(datetime.timezone.utc)
    moments = load_moments(os.path.join(mapdir, "label-rssi-vectors.json"))
    cv = loo(moments)
    same = all_equal_labels(moments)
    live = live_vector(os.path.join(mapdir, "rssi-table.json"), now)
    # No labelled moment means nothing to match against: a fresh RSSI is not a
    # room claim, so mark the live vector UNKNOWN instead of reporting a tie.
    if live["state"] == "fresh" and not moments:
        live = dict(live, state="UNKNOWN", reason="no labelled moments to match against")
    if live["state"] == "fresh":
        pred, dist, tied = nearest(live["dbm"], moments)
        est = {"room": pred, "tied_rooms": tied if pred is None else [pred],
               "distance_dbm": round(dist, 1)}
        confidence = cv["accuracy"] if cv["accuracy"] is not None else 0.0
        if cv["n"] < 10 or cv["accuracy"] is None or cv["accuracy"] <= (cv["majority_baseline_accuracy"] or 0):
            confidence = "UNKNOWN"
    else:
        est = {"room": None, "tied_rooms": [], "distance_dbm": None}
        confidence = "UNKNOWN"
    out = {"generated_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "live": live,
           "estimate": est, "confidence": confidence,
           "loo": cv,
           "labels": {"n": len(moments), "all_equal_dbm": same},
           "note": "one feature, %d labelled moments; accuracy is not a claim of room discrimination"
                   % cv["n"]}
    os.makedirs(mapdir, exist_ok=True)
    with open(os.path.join(mapdir, "rssi-fingerprint.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1, ensure_ascii=False)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Terminal tile map: one model from floorplan.json and map-state.json.

Covers the honesty rules: assumed geometry dashed, an unknown door as '?', fresh
versus ghost people, UNKNOWN for missing or stale files, and the 100-column limit.
"""
import datetime
import importlib.util
import json
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import map_tiles as mt  # noqa: E402

UTC = datetime.timezone.utc
NOW = datetime.datetime(2026, 11, 13, 23, 50, tzinfo=UTC)

FLOOR = {
    "rooms": [
        {"id": "living_room", "label": "living room",
         "area_m2": {"value": 30, "provenance": "assumed"},
         "width_m": {"value": 6.0, "provenance": "assumed"},
         "depth_m": {"value": 5.0, "provenance": "assumed"},
         "position_m": {"x": 0.0, "y": 0.0, "provenance": "assumed"}},
        {"id": "bedroom", "label": "bedroom",
         "area_m2": {"value": 25, "provenance": "assumed"},
         "width_m": {"value": 5.0, "provenance": "assumed"},
         "depth_m": {"value": 5.0, "provenance": "assumed"},
         "position_m": {"x": 6.0, "y": 0.0, "provenance": "assumed"}},
    ],
    "doors": [{"id": "door_living_bedroom", "between": ["living_room", "bedroom"],
               "position_m": {"value": None, "provenance": "unknown"}}],
    "windows": [{"id": "bedroom_window", "room": "bedroom"}],
}


def _state(markers, generated="2026-11-13T23:49:00Z", rooms=None):
    return {"generated_utc": generated, "markers": markers,
            "room_activity": rooms or {
                "living_room": {"last_usable_utc": "2026-11-13T23:48:00+00:00", "activity": 0.01},
                "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00", "activity": 0.02}},
            "rssi": {"text": "rssi (Redmi10): UNKNOWN, no redmi10 rssi"}}


FRESH_ILYA = {
    "ilya": {"room": "bedroom", "confidence": "medium", "why": "label: bedroom_at_mac",
             "age_h": 0.5, "guess": {"room": "bedroom", "confidence": 0.8, "evidence": "fresh"}},
    "rozalia": {"room": "living_room", "confidence": "UNKNOWN", "why": "ghost",
                "age_h": 58.0, "guess": {"room": "living_room", "confidence": 0.1, "evidence": "ghost"}},
    "bruno": {"room": None, "confidence": "UNKNOWN", "why": "no room label ever",
              "guess": {"room": None, "confidence": 0.0, "evidence": "none"}},
}


def _model(state=None, floor=FLOOR, reason=None, phone=None, now=NOW):
    return mt.build_model(floor, reason, state, None if state is not None else "missing",
                          phone, now)


def _rows(model, color=False):
    return mt.map_rows(model, color=color)


def test_golden_frame_from_fixture_plain():
    model = _model(_state(FRESH_ILYA), phone={"age_s": 5.0, "status": "ok",
                                              "collector_t": NOW.timestamp() - 10})
    text = mt.frame(model, NOW, color=False)
    golden = (ROOT / "tests" / "fixtures" / "map_tiles_golden.txt").read_text(encoding="utf-8")
    assert text == golden


def test_fresh_label_and_known_door_still_leave_confidence_low():
    floor = json.loads(json.dumps(FLOOR))
    floor["doors"][0]["position_m"] = {"value": 3.0, "provenance": "measured"}
    model = _model(_state(FRESH_ILYA), floor=floor)
    assert model["confidence"]["level"] == "LOW"
    lines = [line.strip() for line in model["status"]]
    assert any("door known" in line and "people with a fresh label 1 of 3" in line for line in lines)
    assert "raise LOW: measure one room's width+depth (labels/doors don't matter)" in lines


def test_measured_room_size_raises_confidence_without_a_label_or_door():
    floor = json.loads(json.dumps(FLOOR))
    floor["rooms"][0]["width_m"]["provenance"] = "measured"
    floor["rooms"][0]["depth_m"]["provenance"] = "measured"
    model = _model(_state({}), floor=floor)
    assert model["confidence"]["level"] == "MEDIUM"
    lines = [line.strip() for line in model["status"]]
    assert any("rooms measured 1 of 2 (1 room size still assumed)" in line and "door UNKNOWN" in line and "people with a fresh label 0 of 3" in line for line in lines)
    assert ("measure 1 more room's width+depth to finish geometry "
            "(labels/doors don't matter)") in lines
    assert not any("raise LOW" in line for line in lines)


def test_fully_measured_confidence_names_complete_geometry_without_a_false_next_level():
    floor = json.loads(json.dumps(FLOOR))
    for room in floor["rooms"]:
        room["width_m"]["provenance"] = "measured"
        room["depth_m"]["provenance"] = "measured"
    model = _model(_state({}), floor=floor)
    assert model["confidence"]["level"] == "MEDIUM"
    lines = [line.strip() for line in model["status"]]
    assert any("rooms measured 2 of 2 (all sizes measured)" in line for line in lines)
    assert "all room sizes measured; labels/doors don't change the level" in lines
    assert not any("width+depth to finish" in line or "raise LOW" in line for line in lines)


def test_assumed_geometry_is_dashed_and_has_no_solid_wall():
    rows = _rows(_model(_state(FRESH_ILYA)))
    walls = "".join(rows)
    assert ":" in walls                      # dashed plain-mode edges
    assert "-" not in walls and "|" not in walls


def test_unknown_door_is_a_question_tile_not_a_gap_or_solid_wall():
    model = _model(_state(FRESH_ILYA))
    assert model["doors"], "the door between the two rooms is placed on the shared wall"
    x0, y0, _, _ = mt._grid_bounds(model)
    rows = _rows(model)
    for cx, cy in model["doors"]:
        ch = rows[cy - y0][cx - x0]
        assert ch == "?"
    # the shared wall is otherwise dashed, never a solid gap
    cx = model["doors"][0][0]
    column = [rows[r][cx - x0] for r in range(len(rows)) if len(rows[r]) > cx - x0]
    assert " " not in [c for c in column[1:-1]]


def test_fresh_person_is_bright_letter_and_ghost_is_dim_question_mark():
    model = _model(_state(FRESH_ILYA))
    colour = "".join(_rows(model, color=True))
    assert "\x1b[1;92mI\x1b[0m" in colour     # fresh Ilya, bright solid
    assert "\x1b[2;90m?\x1b[0m" in colour     # ghost Rozalia, dim hollow
    assert "I Ilya: fresh label" in mt.frame(model, NOW)


def test_guess_line_names_label_room_and_calls_weight_unvalidated():
    fresh = mt.frame(_model(_state(FRESH_ILYA)), NOW)
    assert "guess bedroom" not in fresh  # fresh Ilya is a fresh label, not a guess

    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
                 "guess": {"room": "bedroom", "confidence": 0.4}},
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 203.7,
                    "guess": {"room": "bedroom", "confidence": 0.4}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert "I Ilya: guess bedroom (40% unvalidated); last label bedroom 8.5d ago" in text
    assert "R Rozalia: guess bedroom (40% unvalidated); last label kitchen_stall 8.5d ago" in text
    assert "(label 8.5d old)" not in text  # the age no longer floats unlabelled
    assert "best guess bedroom" not in text  # the old per-person wording is gone (map header may still say "best guess")


def test_guess_line_fails_closed_on_missing_or_malformed_label():
    markers = [
        {"room": None, "confidence": "UNKNOWN", "age_h": 203.7,
         "guess": {"room": "bedroom", "confidence": 0.4}},
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": None,
         "guess": {"room": "bedroom", "confidence": 0.4}},
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": "old",
         "guess": {"room": "bedroom", "confidence": 0.4}},
    ]
    for marker in markers:
        text = mt.frame(_model(_state({"ilya": marker})), NOW)
        assert "I Ilya: guess bedroom (40% unvalidated); last label UNKNOWN" in text
        assert "last label bedroom" not in text

def test_guess_source_mirrors_the_legend_witnesses():
    # The SVG token has room for the source, not the full legend sentence; the
    # short source must agree with the witnesses _person_line reads and must
    # never claim one from malformed or empty evidence.
    assert mt.guess_source(
        "day prior 10 UTC (learned camera-motion proxy, not occupancy; bedroom; "
        "learned prior 0.62 (n=29, heldout_n=29, heldout_days=29)); last label: ghost"
    ) == "learned hour prior, not occupancy"
    assert mt.guess_source(
        "night prior 21-05 UTC (assumed local night, bedroom; learned camera-motion "
        "proxy, not occupancy; hand-set prior 0.4 (hand-set kept)); last label: ghost"
    ) == "hand-set prior, unvalidated"
    assert mt.guess_source(
        "night prior 21-05 UTC (assumed local night, living_room; room level prior 0.43 "
        "(refused)); last label: ghost"
    ) == "room activity rate"
    assert mt.guess_source("ghost: label bedroom_at_mac is 5.0d old; camera") == "aged last label"
    assert mt.guess_source("no room label ever; camera") is None
    assert mt.guess_source(42) is None


def test_guess_line_names_hand_set_when_evidence_proves_it():
    # Live 2026-12-13: the bedroom night gate was rejected on held-out Brier
    # (learned 0.227 vs hand-set 0.222, night base 0.216), so room_prior kept
    # the hand-set 0.4 and the marker evidence reads "hand-set prior 0.4
    # (learned hour prior does not beat hand-set 0.4 ...)". The legend read
    # only "(40% unvalidated)" while the rejection line sat in the pane cut;
    # it now names the provenance. Absent evidence, a learned value in use,
    # or a malformed (non-string) evidence keeps the plain form: hand-set
    # is claimed only on that witness. The long suffix must never wrap the
    # legend line: at MAX_WIDTH a wrap evicts a reserved derived row, so a
    # line that would overflow first shortens "; last label" to "; label"
    # (keeping both facts), and only then falls back to "(40% hand-set)".
    evidence = ("night prior 21-05 UTC (assumed local night, bedroom; learned "
                "camera-motion proxy, not occupancy; hand-set prior 0.4 "
                "(learned hour prior does not beat hand-set 0.4 on held-out "
                "night hours; hand-set kept)); last label: ghost")
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 757.8,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "bedroom", "confidence": 0.4,
                           "evidence": evidence}},
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 757.7,
                    "label_utc": "2026-11-11T13:45Z",
                    "guess": {"room": "bedroom", "confidence": 0.4,
                              "evidence": evidence}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert "I Ilya: guess bedroom (40% hand-set, unvalidated); last label bedroom 2026-11-11, 31.6d ago" in text
    assert "R Rozalia: guess bedroom (40% hand-set, unvalidated); last label kitchen_stall 2026-11-11, 31.6d ago" in text
    assert "(40% unvalidated)" not in text
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())
    # No wrap: neither person line continues on an indented second row.
    assert not any(l.startswith("  bedroom 2026") or l.startswith("  kitchen_stall 2026")
                   for l in text.splitlines())


    for bad_marker in (
        # learned value in use: "learned prior", no hand-set witness
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
         "guess": {"room": "bedroom", "confidence": 0.55,
                   "evidence": "learned prior 0.55 (n=30, heldout_n=25, heldout_days=22)"}},
        # absent evidence
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
         "guess": {"room": "bedroom", "confidence": 0.4}},
        # malformed evidence
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
         "guess": {"room": "bedroom", "confidence": 0.4, "evidence": 42}},
        # ghost evidence with no prior at all
        {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
         "guess": {"room": "bedroom", "confidence": 0.4,
                   "evidence": "ghost: label bedroom_at_mac is 758 h old"}},
    ):
        line = mt._person_line("ilya", _model(_state({"ilya": bad_marker})))
        assert "hand-set" not in line, line
        assert "(%d%% unvalidated)" % round(bad_marker["guess"]["confidence"] * 100) in line, line

    # Over-wide fallback: a long label room pushes the full suffix past
    # MAX_WIDTH; the line must shorten rather than wrap and evict a row.
    wide = _model(_state({"ilya": {
        "room": "a_room_with_a_longer_name_x", "confidence": "UNKNOWN",
        "age_h": 757.8, "label_utc": "2026-11-11T13:39Z",
        "guess": {"room": "bedroom", "confidence": 0.4, "evidence": evidence}}}))
    line = mt._person_line("ilya", wide)
    assert "(40% hand-set)" in line and ", unvalidated" not in line, line
    assert len(line) <= mt.MAX_WIDTH, line
    # Live 2026-12-13 05:07Z: same hand-set evidence, guess living room.
    # Ilya (bedroom label) fits at 95; Rozalia (kitchen_stall label) was
    # 104 and silently dropped ", unvalidated" while Ilya kept it, so
    # the same provenance read as validated for her alone. The cheaper
    # shortening "; label" (not "; last label") fits her at 99 keeping
    # both facts; the over-wide fallback above must still fire when
    # even that is too long.
    living = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 759.0,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "living_room", "confidence": 0.4,
                           "evidence": evidence}},
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 759.0,
                    "label_utc": "2026-11-11T13:39Z",
                    "guess": {"room": "living_room", "confidence": 0.4,
                              "evidence": evidence}},
    }
    text = mt.frame(_model(_state(living)), NOW)
    assert "I Ilya: guess living room (40% hand-set, unvalidated); last label bedroom 2026-11-11, 31.6d ago" in text
    assert "R Rozalia: guess living room (40% hand-set, unvalidated); label kitchen_stall 2026-11-11, 31.6d ago" in text


def test_guess_line_names_room_level_when_gate_refused():
    # Live 2026-12-23: the living-room night gate is adopted but refused on the
    # newest 7 days (forward_confirmed false), so room_prior keeps the window's
    # measured level 0.43 instead of the hand-set 0.4. The legend must name
    # "room level", not "(43% unvalidated)".
    evidence = ("night prior 21-05 UTC (assumed local night, living_room; room level prior 0.43 "
                "(learned hour prior beats hand-set 0.4 and the night base rate on held-out night "
                "hours; pooled win; not significant once hours are clustered by date (t -0.28, "
                "learned side); refused: the newest 7 days (27 hours) scored learned 0.2549 against "
                "hand-set 0.2119)); last label: ghost")
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 757.8,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "living_room", "confidence": 0.43,
                           "evidence": evidence}},
        "rozalia": {"room": "living_room", "confidence": "UNKNOWN", "age_h": 757.8,
                    "label_utc": "2026-11-11T13:45Z",
                    "guess": {"room": "living_room", "confidence": 0.43,
                              "evidence": evidence}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert "I Ilya: guess living room (43% room activity rate); last label bedroom 2026-11-11, 31.6d ago" in text, text
    assert "R Rozalia: guess living room (43% room activity rate); last label living room 2026-11-11, 31.6d ago" in text, text
    assert "(43% unvalidated)" not in text, text
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines()), text

def test_guess_source_ignores_learned_number_in_a_refusal_reason():
    # Live 2026-12-24 07:17Z: the living-room day gate refused on date
    # clustering and kept the room level 0.52; the refusal reason inside the
    # parentheses cites "learned prior 0.2448" and the day prior prefix names
    # the camera-motion proxy, so the loose substring witness read the refused
    # room level as an adopted learned hour prior in both the legend and the SVG.
    evidence = ("day prior 07 UTC (learned camera-motion proxy, not occupancy; "
                "living_room; room level prior 0.52 (learned prior 0.2448 beats "
                "hand-set pooled, but the margin does not survive clustering by "
                "date (t 0.23, base side): room level 0.524 kept)); last label: ghost")
    assert mt.guess_source(evidence) == "room activity rate"
    # "learned priors stale" is a hand-set reason, not a learned hour in use.
    stale = ("day prior 07 UTC (learned camera-motion proxy, not occupancy; "
             "bedroom; hand-set prior 0.4 (learned priors stale)); last label: ghost")
    assert mt.guess_source(stale) == "hand-set prior, unvalidated"
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 1025.6,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "living_room", "confidence": 0.52,
                           "evidence": evidence}},
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 1025.5,
                    "label_utc": "2026-11-11T13:45Z",
                    "guess": {"room": "living_room", "confidence": 0.52,
                              "evidence": evidence}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert "I Ilya: guess living room (52% room activity rate); last label bedroom 2026-11-11, 42.7d ago" in text, text
    assert "learned hour prior" not in text, text
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines()), text


def test_learned_camera_motion_guess_names_proxy_and_not_occupancy_within_width():
    evidence = ("day prior 20 UTC (learned camera-motion proxy, not occupancy; "
                "living-room hour prior, learned prior 0.57 (n=35, heldout_n=35, "
                "heldout_days=35)); last label: ghost")
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 774.5,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "living_room", "confidence": 0.57,
                           "evidence": evidence}},
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 774.4,
                    "label_utc": "2026-11-11T13:45Z",
                    "guess": {"room": "living_room", "confidence": 0.57,
                              "evidence": evidence}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert ("I Ilya: learned hour prior: living room 57%; not occupancy; "
            "label bedroom 2026-11-11 32.3d") in text
    assert ("R Rozalia: learned hour prior: living room 57%; not occupancy; "
            "label kitchen_stall 2026-11-11 32.3d") in text
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())

def test_ghost_line_dates_the_last_label_instead_of_opaque_hours():
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 208.9,
                 "label_utc": "2026-11-11T13:39Z",
                 "guess": {"room": "bedroom", "confidence": 0.15}},
    }
    model = _model(_state(markers))
    text = mt.frame(model, NOW)
    assert "? Ilya: UNKNOWN, last label bedroom on 2026-11-11, 8.7d ago; too old to place" in text
    assert "208.9 h old" not in text
    assert not any(p == "ilya" for _, _, _, p in model["sprites"])


def test_ghost_label_stops_placing_a_token_at_168h_but_keeps_history():
    for age_h, placed in ((167.9, True), (168.0, False)):
        marker = {"room": "bedroom", "confidence": "UNKNOWN", "age_h": age_h,
                  "label_utc": "2026-11-05T07:02Z",
                  "guess": {"room": "bedroom", "confidence": 0.15}}
        model = _model(_state({"ilya": marker}))
        assert any(p == "ilya" for _, _, _, p in model["sprites"]) is placed, age_h
        line = [l for l in mt.frame(model, NOW).splitlines() if "Ilya:" in l][0]
        if placed:
            assert "last known bedroom" in line and "too old" not in line
        else:
            assert "last label bedroom" in line and "too old to place" in line


def test_guess_line_dates_the_last_label_beside_the_guess_room():
    markers = {
        "ilya": {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 203.8,
                 "label_utc": "2026-11-11T18:33Z",
                 "guess": {"room": "bedroom", "confidence": 0.4}},
    }
    text = mt.frame(_model(_state(markers)), NOW)
    assert "last label bedroom 2026-11-11, 8.5d ago" in text
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())


def test_legend_fails_closed_on_missing_or_malformed_label_date():
    for lutc in (None, "garbage", "2026-99-99T13:39Z", 123):
        marker = {"room": "bedroom", "confidence": "UNKNOWN", "age_h": 208.9,
                  "guess": {"room": "bedroom", "confidence": 0.15}}
        if lutc is not None:
            marker["label_utc"] = lutc
        text = mt.frame(_model(_state({"ilya": marker})), NOW)
        ilya_line = [line for line in text.splitlines() if "Ilya:" in line][0]
        assert "last label bedroom 8.7d old; too old to place" in ilya_line
        assert "208.9 h old" not in ilya_line
        assert "2026-" not in ilya_line


def test_undrawn_room_names_the_recorded_place_instead_of_no_place():
    markers = {
        "rozalia": {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 208.8,
                    "label_utc": "2026-11-05T07:02Z",
                    "guess": {"room": None, "confidence": 0.0}},
    }
    model = _model(_state(markers))
    text = mt.frame(model, NOW)
    assert ("? Rozalia: UNKNOWN, last label kitchen stall "
            "(not drawn) on 2026-11-05, 8.7d ago; too old to place") in text
    assert "Rozalia: no place recorded" not in text
    assert not any(p == "rozalia" for _, _, _, p in model["sprites"])
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())


def test_undrawn_room_fresh_label_keeps_its_freshness():
    marker = {"room": "kitchen_stall", "confidence": "medium", "age_h": 0.25,
              "label_utc": "2026-11-13T23:35Z", "guess": {"room": None, "confidence": 0.0}}
    line = [line for line in mt.frame(_model(_state({"rozalia": marker})), NOW).splitlines()
            if "Rozalia:" in line][0]
    assert line == "Rozalia: fresh label in kitchen stall (not drawn on this map)"


def test_undrawn_room_fails_closed_on_missing_or_malformed_marker():
    for marker in (
        {"room": None, "confidence": "UNKNOWN", "age_h": 208.8},
        {"room": 123, "confidence": "UNKNOWN", "age_h": 208.8},
    ):
        text = mt.frame(_model(_state({"rozalia": marker})), NOW)
        assert "Rozalia: no place recorded (UNKNOWN)" in text

    marker = {"room": "kitchen_stall", "confidence": "UNKNOWN", "age_h": 208.8,
              "label_utc": "garbage"}
    line = [line for line in mt.frame(_model(_state({"rozalia": marker})), NOW).splitlines()
            if "Rozalia:" in line][0]
    assert "last label kitchen stall (not drawn) 8.7d old; too old to place" in line
    assert "2026-" not in line


def test_missing_floorplan_is_unknown_and_draws_no_rooms():
    model = _model(_state(FRESH_ILYA), floor=None, reason="missing")
    text = mt.frame(model, NOW)
    assert "Map UNKNOWN: floorplan.json missing" in text
    assert "+" not in "".join(_rows(model))


def test_missing_map_state_is_unknown_and_hides_sprites():
    model = _model(None)
    text = mt.frame(model, NOW)
    assert "Best guess UNKNOWN: map-state.json missing" in text
    assert model["sprites"] == []


def test_stale_state_is_flagged_and_sprites_are_hidden():
    model = _model(_state(FRESH_ILYA, generated="2026-11-13T22:00:00Z"))
    text = mt.frame(model, NOW)
    assert "Best guess STALE" in text
    assert model["sprites"] == []


def test_camera_age_is_derived_from_last_usable_bucket_when_no_age_field():
    # Age without age_s counts from the bucket's coverage-window end, per map_render.
    rooms = {"living_room": {"last_usable_utc": "2026-11-13T23:25:00+00:00", "activity": 0.01},
             "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00", "activity": 0.02,
                         "state": "historical"}}
    model = _model(_state(FRESH_ILYA, rooms=rooms))
    lines = [s for s in model["status"] if s.startswith("activity living")]
    assert lines and "10 min" in lines[0] and "fresh" in lines[0]


def test_camera_age_field_adds_time_since_render():
    # age_s was measured when the state was rendered 10 min before NOW; the producer's bar
    # scale is 30 min, so an 11 min old bucket is still current, not stale.
    rooms = {"living_room": {"last_usable_utc": "2026-11-13T23:48:00+00:00",
                             "activity": 0.01, "age_s": 60.0},
             "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                         "activity": 0.02, "age_s": None}}
    state = _state(FRESH_ILYA, generated="2026-11-13T23:40:00Z", rooms=rooms)
    model = _model(state)
    living = [s for s in model["status"] if s.startswith("activity living")][0]
    assert "11 min" in living and "(fresh)" in living and "(stale)" not in living
    assert mt._camera_age(rooms["living_room"], NOW, None) is None   # no render time: UNKNOWN
    assert mt._camera_age(rooms["living_room"], NOW, "2026-11-13T23:55:00Z") == 60.0  # clamped
    assert model["sprites"], "sprites stay until the map state is 30 min old"

def test_activity_lines_explain_bucket_clock_with_a_separate_frame_line():
    act = {"_newest_frame_utc": "2026-11-13T23:49:50+00:00",
           "_newest_frame_by_room": {"living_room": "2026-11-13T23:49:10+00:00",
                                     "bedroom": "2026-11-13T20:49:50+00:00"},
           "living_room": {"last_usable_utc": "2026-11-13T23:48:00+00:00", "activity": 0.01},
           "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00", "activity": 0.02}}
    state = {"generated_utc": "2026-11-13T23:49:00Z", "markers": FRESH_ILYA,
             "room_activity": act, "rssi": {"text": "UNKNOWN"}}
    status = _model(state)["status"]
    rooms = [s for s in status if s.startswith(("activity living", "activity bedroom"))]
    assert len(rooms) == 2
    assert all("camera" not in s for s in rooms)
    # The explainer is a derived line now (2026-12-13): core status must not
    # carry it, so its row funds the night-prior exposure reserve. It still
    # exists exactly once, in derived_status_lines.
    assert not [s for s in status if s.startswith("activity age = ")]
    derived = mt.derived_status_lines("/nonexistent-site", state, NOW)
    notes = [s for s in derived if s.startswith("activity age = ")]
    assert len(notes) == 1 and "15-min bucket" in notes[0] and "not camera health" in notes[0]
    frames = [s for s in status if s.startswith("camera frame ") and not s.endswith("(room-specific)")]
    assert len(frames) == 1 and "10 s old" in frames[0]
    # "newest usable frame", not "newest frame": the per-room ages are kept frames, and a
    # dark-but-arriving camera's newest attempt is newer than them (2026-12-19 05:22Z).
    assert "one room only" not in frames[0] and "newest usable frame:" in frames[0] and "last usable:" not in frames[0]
    assert "newest frame:" not in frames[0]
    assert "living-room 50 s" in frames[0] and "bedroom 3 h" in frames[0]

def test_camera_frame_line_names_the_activity_snapshot_run_time():
    # Live 2026-01-02 10:21Z: the producer publishes activity.json every ~11 min,
    # so the pane showed "camera frame 9 min old; ... bedroom 11 min" beside
    # "latest bedroom camera attempt 117 s ago: image captured" (a kept frame the
    # snapshot had not yet processed). The run time reconciles the two lines;
    # a missing, malformed or zone-less stamp adds nothing rather than assuming.
    act = {"_newest_frame_utc": "2026-11-13T23:49:50+00:00",
           "_newest_frame_by_room": {"living_room": "2026-11-13T23:49:10+00:00",
                                     "bedroom": "2026-11-13T20:49:50+00:00"},
           "living_room": {"last_usable_utc": "2026-11-13T23:48:00+00:00", "activity": 0.01},
           "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00", "activity": 0.02}}
    def frame_line(stamp):
        snap = dict(act)
        if stamp is not None:
            snap["_generated_utc"] = stamp
        state = {"generated_utc": "2026-11-13T23:49:00Z", "markers": FRESH_ILYA,
                 "room_activity": snap, "rssi": {"text": "UNKNOWN"}}
        return [s for s in _model(state)["status"] if s.startswith("camera frame ")][0]
    same_day = frame_line("2026-11-13T23:41:12+00:00")
    assert same_day.endswith(" (activity run 23:41Z)"), same_day
    assert "newest usable frame: living-room 50 s, bedroom 3 h" in same_day
    assert frame_line("2026-11-12T22:10:00Z").endswith(" (activity run 11-12 22:10Z)")
    for bad in (None, "", "not-a-date", "2026-11-13T23:41:12"):
        assert "(activity run" not in frame_line(bad), bad

def test_activity_line_marks_floor_luma_dim_from_mean_luma_without_flag():
    # Live 2026-12-13 00:30Z: map-state.json written before the renderer learned
    # the `dim` flag carries mean_luma 16.8 with no flag; the terminal view
    # read the missing flag as "not dim" and printed a floor bucket as fresh
    # stillness. Tiles now derive dim from mean_luma < DIM_LUMA as well.
    rooms = {"living_room": {"last_usable_utc": "2026-11-13T23:48:00+00:00",
                             "activity": 0.01, "mean_luma": 16.9},
             "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                         "activity": 0.02, "mean_luma": 78.0}}
    status = _model(_state(FRESH_ILYA, rooms=rooms))["status"]
    living = [s for s in status if s.startswith("activity living")][0]
    bedroom = [s for s in status if s.startswith("activity bedroom")][0]
    assert "dim, motion unmeasurable" in living
    assert "dim, motion unmeasurable" not in bedroom

def test_activity_line_names_historical_cause_from_producer():
    # Live 2026-12-15 14:45Z: pane read "activity living 30 min (stale)" and
    # "camera frame 5 min old" with no link; map-state cause said the frame was
    # recent but had no usable bucket (living pairs=0) / too few pairs
    # (bedroom pairs=2, need 3). The pane must carry that cause.
    rooms = {"living_room": {"last_usable_utc": "2026-11-13T23:15:00+00:00",
                             "activity": 0.01, "mean_luma": 114.0, "state": "historical",
                             "cause": "camera frame recent, newest 5 min old, but no usable activity bucket"},
             "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                         "activity": 0.02, "mean_luma": 82.9, "state": "historical",
                         "cause": "camera frame recent, newest 20 min old, but no usable activity bucket (newest buckets have only 2 measurable pairs, need 3)"}}
    status = _model(_state(FRESH_ILYA, rooms=rooms))["status"]
    living = [s for s in status if s.startswith("activity living")][0]
    bedroom = [s for s in status if s.startswith("activity bedroom")][0]
    assert living.endswith("; frame recent, no usable bucket")
    # The count is kept: "sparse" alone reads as silence, the pairs say frames came.
    assert bedroom.endswith("; frame recent, bucket sparse (2 pairs, need 3)")
    single = {"bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                          "activity": 0.02, "state": "historical",
                          "cause": "camera frame recent, newest 3 min old, but no usable activity bucket (newest buckets have only 1 measurable pair, need 3)"}}
    line = [s for s in _model(_state(FRESH_ILYA, rooms=single))["status"]
            if s.startswith("activity bedroom")][0]
    assert line.endswith("; frame recent, bucket sparse (1 pair, need 3)")
    # A dim newest bucket is named as the sensor floor, not sparsity, and says how usual
    # that is for the room and hour: a state with no frame history refuses the claim.
    dimroom = {"living_room": {"last_usable_utc": "2026-11-13T23:15:00+00:00",
                               "activity": 0.01, "mean_luma": 23.3, "state": "historical",
                               "cause": "camera frame recent, newest 7 min old, but no usable activity bucket (newest bucket dim: mean luma 20 below 20, motion unmeasurable)"}}
    dimline = [s for s in _model(_state(FRESH_ILYA, rooms=dimroom))["status"]
               if s.startswith("activity living")][0]
    assert dimline.endswith("; frame recent, bucket dim, motion unmeasurable"
                            "; dim usualness UNKNOWN (no frame history for this hour)")
    assert "sparse" not in dimline
    # With frame history the pane states the share instead of refusing.
    dimroom["living_room"]["dim_history"] = {"hour": 23, "frames": 100, "dim": 16,
                                             "dim_dates": 8, "dates": 41,
                                             "short": "dim on 8/41 dates at 23Z; 16% of 100 frames"}
    dimline2 = [s for s in _model(_state(FRESH_ILYA, rooms=dimroom))["status"]
                if s.startswith("activity living")][0]
    assert dimline2.endswith("; frame recent, bucket dim, motion unmeasurable"
                             "; dim on 8/41 dates at 23Z; 16% of 100 frames")
    # Unknown producer cause text is omitted, never echoed or guessed.
    rooms2 = {"living_room": {"last_usable_utc": "2026-11-13T23:15:00+00:00",
                              "activity": 0.01, "state": "historical", "cause": "some novel producer wording"},
              "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                          "activity": 0.02, "state": "historical", "cause": "camera unreachable or blind"}}
    status2 = _model(_state(FRESH_ILYA, rooms=rooms2))["status"]
    living2 = [s for s in status2 if s.startswith("activity living")][0]
    bedroom2 = [s for s in status2 if s.startswith("activity bedroom")][0]
    assert "some novel" not in living2 and "frame recent" not in living2
    assert bedroom2.endswith("; camera unreachable/blind")
    rooms3 = {"living_room": {"last_usable_utc": "2026-11-13T23:15:00+00:00",
                              "activity": 0.01, "state": "historical",
                              "cause": "camera frame recent, newest 7 min old, but no usable activity bucket"},
              "bedroom": {"last_usable_utc": "2026-11-13T20:00:00+00:00",
                          "activity": 0.02, "state": "historical",
                          "cause": "camera host reachable but has no camera device (device missing, not unreachable)"}}
    bedroom3 = [s for s in _model(_state(FRESH_ILYA, rooms=rooms3))["status"]
                if s.startswith("activity bedroom")][0]
    assert bedroom3.endswith("; camera device unavailable")


def test_activity_sparse_suffix_does_not_claim_frame_recent_when_old():
    # 2026-12-26: the newest usable bedroom frame is 76 min old (over the 30-min
    # "recent" window) but its 14:15Z bucket had one pair (<3), newer than the
    # last usable 12-24 bucket. The suffix names sparsity without "frame recent".
    rooms = {"bedroom": {"last_usable_utc": "2026-12-24T15:30:00+00:00",
                         "activity": 0.02, "state": "historical",
                         "cause": "newest buckets have only 1 measurable pair, need 3; "
                                  "camera host unreachable (ssh/scp failed, no frame)"}}
    line = [s for s in _model(_state(FRESH_ILYA, rooms=rooms))["status"]
            if s.startswith("activity bedroom")][0]
    assert "; bucket sparse (1 pair, need 3); camera host unreachable" in line
    assert "frame recent" not in line
def test_activity_dim_suffix_keeps_gap_cause_when_old():
    # 2026-12-26: for a dim newest bucket the renderer appends the dim-usualness
    # clause inside `extra`, so `cause` holds two "; " separators; the pane must
    # keep the trailing gap cause, not truncate at the first separator.
    rooms = {"bedroom": {"last_usable_utc": "2026-12-24T15:30:00+00:00",
                         "activity": 0.02, "state": "historical",
                         "cause": "newest bucket dim: mean luma 12 below 20, motion unmeasurable; "
                                  "dim on 3 of 33 dates at 21Z: 5% of 165 frames; "
                                  "camera host unreachable (ssh/scp failed, no frame)"}}
    line = [s for s in _model(_state(FRESH_ILYA, rooms=rooms))["status"]
            if s.startswith("activity bedroom")][0]
    assert "; bucket dim, motion unmeasurable; dim usualness UNKNOWN (no frame history for this hour)" in line
    assert "; camera host unreachable" in line
    assert "frame recent" not in line


def test_activity_dim_suffix_does_not_repeat_clause_without_gap_cause():
    # 2026-12-26 review: with no trailing gap cause, rsplit("; ") yields the dim
    # usualness clause itself; the dim branch must not append it a second time.
    short = "dim on 3 of 33 dates at 21Z: 5% of 165 frames"
    for dim_clause in (short, "dim usualness UNKNOWN (no frame history for this hour)"):
        rooms = {"bedroom": {"last_usable_utc": "2026-12-24T15:30:00+00:00",
                             "activity": 0.02, "state": "historical",
                             "cause": "newest bucket dim: mean luma 12 below 20, "
                                      "motion unmeasurable; " + dim_clause}}
        if dim_clause == short:
            rooms["bedroom"]["dim_history"] = {"short": short}
        line = [s for s in _model(_state(FRESH_ILYA, rooms=rooms))["status"]
                if s.startswith("activity bedroom")][0]
        assert line.count(dim_clause) == 1, line
        assert "camera" not in line, line


def test_camera_attempt_line_separates_latest_failure_from_last_usable_frame(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now.timestamp() - 8 * 3600},
        {"room": "living room", "status": "ok", "captured_at_epoch_s": now.timestamp() - 30},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed to 192.168.8.214",
         "captured_at_epoch_s": now.timestamp() - 70},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    line = mt.camera_attempt_line(str(tmp_path), now)

    assert line == ("latest bedroom camera attempt 70 s ago: UNKNOWN "
                    "(Mac connection unavailable; last usable image 8 h ago)")
    assert "192.168.8.214" not in line

def test_camera_attempt_line_omits_last_usable_when_prior_ok_is_unreadable(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": "soon"},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed to 192.168.8.214",
         "captured_at_epoch_s": now.timestamp() - 70},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert line == "latest bedroom camera attempt 70 s ago: UNKNOWN (Mac connection unavailable)"
    assert "last usable" not in line


def test_camera_attempt_line_names_how_long_the_failures_have_run(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [{"room": "bedroom", "status": "ok", "captured_at_epoch_s": now.timestamp() - 3 * 3600}]
    # Nine failed attempts, one every 4 min: the run started 33 min before now.
    for i in range(9):
        rows.append({"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
                     "reason": "scp: Connection closed to 192.168.8.214",
                     "captured_at_epoch_s": now.timestamp() - 60 - 240 * (8 - i)})
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    line = mt.camera_attempt_line(str(tmp_path), now)

    assert line == ("latest bedroom camera attempt 60 s ago: UNKNOWN "
                    "(Mac connection unavailable; no answer for 33 min; last usable image 3 h ago)")


def test_camera_attempt_line_short_failure_run_is_not_named(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "captured_at_epoch_s": now.timestamp() - 600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "reason": "scp: Connection closed to 192.168.8.214",
         "captured_at_epoch_s": now.timestamp() - 70},
    ]
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    line = mt.camera_attempt_line(str(tmp_path), now)

    assert "no answer for" not in line


def test_camera_attempt_line_streak_breaks_on_a_long_gap(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [{"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
             "reason": "scp: Connection closed to 192.168.8.214",
             "captured_at_epoch_s": now.timestamp() - 3 * 3600}]
    for i in range(9):
        rows.append({"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
                     "reason": "scp: Connection closed to 192.168.8.214",
                     "captured_at_epoch_s": now.timestamp() - 60 - 240 * (8 - i)})
    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")

    line = mt.camera_attempt_line(str(tmp_path), now)

    # Last night's failure 3 h earlier is a separate run: tonight's is 33 min, not 3 h.
    assert "no answer for 33 min" in line


def test_camera_attempt_line_marks_old_success_unknown_now(tmp_path):
    import json

    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"room": "bedroom", "status": "ok",
                              "captured_at_epoch_s": now.timestamp() - 8 * 3600}) + "\n")

    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt 8 h ago: UNKNOWN (last result: image captured)")

def test_camera_attempt_line_blind_names_last_non_dark_usable(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": now.timestamp() - 5400},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt 60 s ago: camera marked blind after near-black, flat frames "
        "for 10 min; last usable image 90 min ago")


def test_camera_attempt_line_blind_without_dark_flat_evidence_stays_generic(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    row = {"room": "bedroom", "status": "blind", "captured_at_epoch_s": now.timestamp() - 60}
    log.write_text(json.dumps(row) + "\n")
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt 60 s ago: frame marked blind; last usable image >60 s ago")


def test_camera_attempt_line_dark_ok_frame_is_not_an_image_captured(tmp_path):
    # Live 2026-12-13 02:16Z: four bedroom frames were recorded status ok with
    # mean luma 0.0-0.54 (dark_flat) before the run was long enough to be
    # declared blind. The supply line counts them as lost and the last-usable
    # walk skips them, so the attempt line must not call them a captured image.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": now.timestamp() - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 120},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert line == ("latest bedroom camera attempt 2 min ago: dark frame (not a usable image); "
                    "near-black usualness UNKNOWN (too little frame history for this hour) "
                    "for 2 min; last usable image 60 min ago"), line


def _dark_history_rows(hour, dates=12, dark_dates=8, room="bedroom"):
    """Retained frames for one room at one UTC hour: 4 a date, the first near-black on ``dark_dates``."""
    rows = []
    start = datetime.date(2026, 11, 20)
    for d in range(dates):
        day = start + datetime.timedelta(days=d)
        for i in range(4):
            t = datetime.datetime(day.year, day.month, day.day, hour, tzinfo=UTC) + datetime.timedelta(seconds=30 * i)
            rows.append({"room": room, "status": "ok", "mean_luma": 0.2 if (i == 0 and d < dark_dates) else 40.0,
                         "captured_at_epoch_s": t.timestamp()})
    return rows


def test_camera_attempt_line_says_a_night_dark_frame_is_ordinary(tmp_path):
    # A dark bedroom frame at 23Z is the room being dark, not a broken camera: near-black was
    # seen at that hour on 8 of 12 retained dates, so the line must say so.
    import json
    now = datetime.datetime(2026, 12, 5, 23, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = _dark_history_rows(23)
    rows.append({"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 120})
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "ordinary: near-black here at 23Z on 8 of 12 dates" in line, line


def test_camera_attempt_line_calls_a_daytime_dark_frame_unusual(tmp_path):
    # Same evidence at 07Z is not ordinary: a dark frame by day means the camera saw nothing.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = _dark_history_rows(7)
    rows.append({"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 120})
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "not ordinary: near-black here on only 8 of 12 dates" in line, line

def test_camera_attempt_line_near_black_ok_frame_is_not_a_usable_image(tmp_path):
    # Live 2026-12-13 06:19Z: a bedroom dawn frame at mean luma 2.29 with grid
    # stdev 3.06 failed dark_flat (which also needs stdev < 3) and read ok, so
    # the attempt line said "image captured" and "last usable image 5 min ago"
    # while the core camera line said bedroom last usable 9 h ago. No usable ok
    # frame exists under DARK_LUMA (4.0); the flag alone is not the gate.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 80.0,
         "captured_at_epoch_s": now.timestamp() - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 2.29,
         "captured_at_epoch_s": now.timestamp() - 300},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "image captured" not in line, line
    assert "dark frame (not a usable image)" in line, line
    assert "last usable image 60 min ago" in line, line

def test_camera_attempt_line_stale_dark_frame_is_not_a_success(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text(json.dumps({"room": "bedroom", "status": "ok", "dark_flat": True,
                              "captured_at_epoch_s": now.timestamp() - 8 * 3600}) + "\n")
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt 8 h ago: UNKNOWN (last result: dark frame (not a usable image))")

def test_camera_attempt_line_blind_run_stops_at_gap_and_at_usable_row(tmp_path):
    # A gap larger than twice the run median breaks continuity (decide_blind):
    # older dark rows before the gap must not inflate the stated blind duration.
    # Live shape 2026-12-13: 49 dark_flat rows, last usable 20:27Z, blind run ~3h.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": t - 7200},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 7000},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 6600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "camera marked blind after near-black, flat frames for 60 s" in line, line
    assert "for 2 h" not in line


def test_camera_attempt_line_blind_omits_run_age_when_run_unreadable(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": "bad"},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": now.timestamp() - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "marked blind for" not in line, line

def test_camera_attempt_line_blind_tail_truncation_reads_as_lower_bound(tmp_path):
    # Live 2026-12-13 01:28Z: the 64KiB tail held ~5h of signatures and the
    # blind run start sat 0.9h from its edge (~16 min of headroom); a longer
    # blind would read shorter as its start slid out of the window. A run
    # that reaches the first tail line with no prior non-dark row is a lower
    # bound ('>'), never a shrunk exact age.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 3600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert line == ("latest bedroom camera attempt 60 s ago: camera marked blind after near-black, flat frames "
                    "for >60 min; last usable image >60 min ago"), line


def test_camera_attempt_line_unreachable_names_preceding_blind_run(tmp_path):
    # Live 2026-12-13: usable 13:13Z, ok-dark_flat then blind 13:36-14:13Z,
    # mac_unreachable from 14:17Z. The unreachable branch must name the blind
    # period before it, not shrink the unseen span to the upload failure.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": t - 5400},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 3000},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": t - 2400},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": t - 600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt 60 s ago: UNKNOWN (Mac connection unavailable; "
        "no answer for 40 min; last usable image 90 min ago; blind on camera for 60 min before that)")

def test_camera_attempt_line_dark_run_includes_near_black_unflagged(tmp_path):
    # Retained 2026-12-13 06:19-06:32Z: blind run interleaved with ok/False
    # near-black rows at luma 2.29-3.4. _blind_run_age walked dark_flat only,
    # so the unflagged row broke the run and shrank its stated span.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 80.0,
         "captured_at_epoch_s": t - 5400},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "mean_luma": 1.5,
         "captured_at_epoch_s": t - 3600},
        {"room": "bedroom", "status": "ok", "dark_flat": False, "mean_luma": 2.29,
         "captured_at_epoch_s": t - 1800},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "mean_luma": 1.0,
         "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "camera marked blind after near-black, flat frames for 60 min" in line, line
    assert "last usable image 90 min ago" in line, line


def test_camera_attempt_line_unreachable_without_blind_run_omits_clause(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": t - 5400},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "blind on camera" not in line, line
    assert "last usable image 90 min ago" in line, line


def test_camera_attempt_line_preceding_blind_fails_closed_on_bad_stamp(tmp_path):
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": "bad"},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
         "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "blind on camera" not in line, line


def test_camera_attempt_line_no_camera_names_preceding_blind_run(tmp_path):
    # Symmetry twin of the mac_unreachable case: a blind run before a
    # mac_no_camera suffix shrank the same way (cut wake's hypothesis,
    # 2026-12-13). Any unavailable suffix names the preceding blind run.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": False, "captured_at_epoch_s": t - 5400},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": t - 3600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_no_camera",
         "captured_at_epoch_s": t - 600},
        {"room": "bedroom", "status": "unavailable", "reason_code": "mac_no_camera",
         "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "camera device unavailable" in line, line
    assert "blind on camera for 60 min before that" in line, line
    assert "last usable image 90 min ago" in line, line

def test_camera_attempt_line_blind_gap_break_is_not_truncated(tmp_path):
    # A continuity gap inside the window ends the run exactly: older dark
    # rows before the gap must not inflate it, and the '>' lower-bound mark
    # must not appear even though the gap reaches toward the window edge.
    import json
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    t = now.timestamp()
    rows = [
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 7200},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 7000},
        {"room": "bedroom", "status": "ok", "dark_flat": True, "captured_at_epoch_s": t - 6600},
        {"room": "bedroom", "status": "blind", "dark_flat": True, "captured_at_epoch_s": t - 60},
    ]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    line = mt.camera_attempt_line(str(tmp_path), now)
    assert "camera marked blind after near-black, flat frames for 60 s" in line, line
    assert "for >" not in line, line
    assert "last usable image >2 h ago" in line, line



def _attempt_site(tmp_path, now, router=None):
    import json
    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({
        "room": "bedroom", "status": "unavailable", "reason_code": "mac_unreachable",
        "reason": "scp: Connection closed ilya@192.168.8.214:/tmp/x.swift",
        "captured_at_epoch_s": now.timestamp() - 90}) + "\n")
    if router is not None:
        (tmp_path / "network").mkdir(exist_ok=True)
        (tmp_path / "network/router.jsonl").write_text(json.dumps(router) + "\n")
    return str(tmp_path)


def test_camera_attempt_line_does_not_infer_a_cause_from_wifi_presence(tmp_path, monkeypatch):
    """A fresh Wi-Fi association does not explain why this camera connection failed."""
    # Reverse DNS for the camera address exists on the dev host only; pin it so CI agrees.
    monkeypatch.setattr(mt.socket, "gethostbyaddr",
                        lambda ip: ("iMac-Rozalia.local", [], [ip]))
    # The neighbour table is host state: pin it UNKNOWN so the test reads only the listing.
    monkeypatch.setattr(mt, "_arp_answer", lambda ip: None)
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    router = {"ts": now.timestamp() - 45, "ok": True,
              "clients": [{"name": "iMac-Rozalia", "dbm": -29}]}
    line = mt.camera_attempt_line(_attempt_site(tmp_path, now, router), now)
    assert line == ("latest bedroom camera attempt 90 s ago: UNKNOWN "
                    "(Mac connection unavailable; host listed on Wi-Fi 45 s ago, but that listing "
                    "does not prove it answers)")
    router["clients"] = [{"name": "iPhone", "dbm": -40}]
    line = mt.camera_attempt_line(_attempt_site(tmp_path, now, router), now)
    assert "host not in the Wi-Fi client list 45 s ago" in line


def test_camera_attempt_line_reports_a_measured_arp_answer(tmp_path, monkeypatch):
    """Listed on Wi-Fi plus a settled neighbour entry splits "reachable" from "not answering"."""
    monkeypatch.setattr(mt.socket, "gethostbyaddr",
                        lambda ip: ("iMac-Rozalia.local", [], [ip]))
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    router = {"ts": now.timestamp() - 45, "ok": True, "clients": [{"name": "iMac-Rozalia"}]}
    site = _attempt_site(tmp_path, now, router)
    for answer, expected in ((False, "but it did not answer a network probe"),
                             (True, "and answered a network probe")):
        monkeypatch.setattr(mt, "_arp_answer", lambda ip, a=answer: a)
        line = mt.camera_attempt_line(site, now)
        assert "host listed on Wi-Fi 45 s ago" in line and expected in line


def test_arp_answer_reads_the_neighbour_state_not_the_client_list(monkeypatch):
    """FAILED/INCOMPLETE is a measured no; a missing entry is UNKNOWN; other states are a yes."""
    import subprocess

    def fake(stdout, rc=0):
        monkeypatch.setattr(mt.subprocess, "run",
                            lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, stdout, ""))
    fake("192.168.8.214 dev enp42s0 FAILED\n")
    assert mt._arp_answer("192.168.8.214") is False
    fake("192.168.8.214 lladdr aa:bb:cc:dd:ee:ff REACHABLE\n")
    assert mt._arp_answer("192.168.8.214") is True
    fake("")
    assert mt._arp_answer("192.168.8.214") is None
    fake("", rc=2)
    assert mt._arp_answer("192.168.8.214") is None


def test_camera_attempt_line_keeps_a_stale_or_failed_router_read_unknown(tmp_path):
    """A stale listing must not explain a silent camera, in either direction."""
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    for router in ({"ts": now.timestamp() - 3600, "ok": True,
                    "clients": [{"name": "iMac-Rozalia", "dbm": -29}]},
                   {"ts": now.timestamp() - 45, "ok": False, "clients": []}):
        line = mt.camera_attempt_line(_attempt_site(tmp_path, now, router), now)
        assert line == "latest bedroom camera attempt 90 s ago: UNKNOWN (Mac connection unavailable)"
    assert mt.camera_attempt_line(_attempt_site(tmp_path, now), now) == (
        "latest bedroom camera attempt 90 s ago: UNKNOWN (Mac connection unavailable)")


def test_camera_attempt_line_reads_the_newest_successful_router_poll(tmp_path, monkeypatch):
    """A skipped poll (router over its load limit) must not hide the fresh listing before it."""
    monkeypatch.setattr(mt.socket, "gethostbyaddr",
                        lambda ip: ("iMac-Rozalia.local", [], [ip]))
    monkeypatch.setattr(mt, "_arp_answer", lambda ip: None)
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    site = _attempt_site(tmp_path, now, {"ts": 0})
    (tmp_path / "network").mkdir(exist_ok=True)
    good = {"ts": now.timestamp() - 45, "ok": True, "clients": [{"name": "iMac-Rozalia"}]}
    skipped = {"ts": now.timestamp() - 5, "ok": False, "clients": [],
               "error": "skipped: router over its self-limit"}
    path = tmp_path / "network/router.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in (good, skipped)) + "\n")
    assert mt.camera_attempt_line(site, now) == (
        "latest bedroom camera attempt 90 s ago: UNKNOWN "
        "(Mac connection unavailable; host listed on Wi-Fi 45 s ago, but that listing "
        "does not prove it answers)")
    # The bound still applies to that read's own ts: an old success stays UNKNOWN.
    old = dict(good, ts=now.timestamp() - mt.ROUTER_FRESH_S - 1)
    path.write_text("\n".join(json.dumps(r) for r in (old, skipped)) + "\n")
    assert mt.camera_attempt_line(site, now) == (
        "latest bedroom camera attempt 90 s ago: UNKNOWN (Mac connection unavailable)")


def test_camera_attempt_line_keeps_non_object_router_evidence_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(mt.socket, "gethostbyaddr",
                        lambda ip: ("iMac-Rozalia.local", [], [ip]))
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    malformed = ([], 1, {"ts": now.timestamp() - 45, "ok": True, "clients": 1})
    for router in malformed:
        line = mt.camera_attempt_line(_attempt_site(tmp_path, now, router), now)
        assert line == "latest bedroom camera attempt 90 s ago: UNKNOWN (Mac connection unavailable)"

def test_camera_attempt_line_fails_closed_for_missing_or_malformed_log(tmp_path):
    now = datetime.datetime(2026, 12, 5, 7, 44, tzinfo=UTC)
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt UNKNOWN (no readable attempt record)")

    log = tmp_path / "spatial/work/household/signatures.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text('{"room":"bedroom"\n')
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt UNKNOWN (recent attempt record unreadable)")

    log.write_text('{"room":"bedroom","status":"ok","captured_at_epoch_s":' + str(10**400) + '}\n')
    assert mt.camera_attempt_line(str(tmp_path), now) == (
        "latest bedroom camera attempt UNKNOWN (attempt time unreadable)")


def test_producer_state_is_authoritative_over_the_bar_scale():
    # The previous 300/900 s thresholds called this bucket stale while the producer said current.
    now = datetime.datetime(2026, 11, 20, 17, 18, 23, tzinfo=UTC)
    rooms = {"living_room": {"last_usable_utc": "2026-11-20T17:00:00+00:00",
                             "activity": 0.01, "age_s": 1103.2, "state": "current"},
             "bedroom": {"last_usable_utc": "2026-11-20T17:16:00+00:00",
                         "activity": 0.02, "age_s": 143.0, "state": "historical"}}
    state = _state(FRESH_ILYA, generated="2026-11-20T17:18:23Z", rooms=rooms)
    status = _model(state, now=now)["status"]
    living = [s for s in status if s.startswith("activity living")][0]
    bedroom = [s for s in status if s.startswith("activity bedroom")][0]
    assert "18 min" in living and "(fresh)" in living
    assert "2 min" in bedroom and "(last usable frame)" in bedroom


def test_fresh_activity_bar_keeps_one_tick_near_the_limit():
    # Live 2026-12-16 02:58Z: HEAD frame read "activity living [..........]
    # 28 min (fresh)" -- the 1800s bar scale rounded (1-age/1800) to zero
    # while the producer still called the bucket current. A positive
    # fraction must keep one tick; exactly stale stays empty.
    now = datetime.datetime(2026, 12, 16, 2, 58, tzinfo=UTC)
    rooms = {"living_room": {"last_usable_utc": "2026-12-16T02:30:00+00:00",
                             "activity": 0.01, "age_s": 1680.0, "state": "current"},
             "bedroom": {"last_usable_utc": "2026-12-16T02:28:00+00:00",
                         "activity": 0.02, "age_s": 1800.0, "state": "historical"}}
    state = _state(FRESH_ILYA, generated="2026-12-16T02:58:00Z", rooms=rooms)
    status = _model(state, now=now)["status"]
    living = [s for s in status if s.startswith("activity living")][0]
    bedroom = [s for s in status if s.startswith("activity bedroom")][0]
    assert "[#.........]" in living and "28 min" in living and "(fresh)" in living
    assert "[..........]" in bedroom and "30 min" in bedroom and "(last usable frame)" in bedroom
    assert mt._bar(0.0) == ".........."
    assert mt._bar(0.001) == "#........."
    assert mt._bar(None) == "UNKNOWN   "

def test_camera_frame_age_fails_closed_on_missing_or_malformed_stamp():
    base = _state(FRESH_ILYA)
    base["room_activity"]["_newest_frame_utc"] = "not-a-date"
    status = _model(base)["status"]
    assert "camera frame UNKNOWN (no dated frame in either room in activity.json)" in status
    base["room_activity"]["_newest_frame_utc"] = "2026-11-13T23:49:50"
    assert any(s.startswith("camera frame UNKNOWN") for s in _model(base)["status"])
    assert mt._frame_age(None, NOW) is None
    assert mt._frame_age({}, NOW) is None


def test_host_reboot_is_named_only_when_it_explains_a_camera_gap():
    # Live 2026-12-14 02:30Z: after a 4h37 shutdown the map read "bedroom 5 h"
    # with nothing saying the host itself had been off, which points a reader
    # at the bedroom camera. The clause is conditional so an ordinary host
    # adds no row to the 41-row pane.
    gap = mt._gap_text(5 * 3600)
    line = mt.host_uptime_clause(NOW, [120, 5 * 3600], uptime_s=600)
    assert line is not None and line.startswith("host rebooted 10 min ago (")
    assert "include downtime, not only camera loss" in line
    assert len(line) <= mt.MAX_WIDTH
    assert gap  # the gap wording is the same band the camera line uses
    assert mt.host_uptime_clause(NOW, [120, 5 * 3600], uptime_s=6 * 3600) is None
    assert mt.host_uptime_clause(NOW, [], uptime_s=600) is None
    assert mt.host_uptime_clause(NOW, [None, "x"], uptime_s=600) is None


def test_every_frame_line_fits_one_hundred_columns():
    long_state = _state({"ilya": {"room": "bedroom", "confidence": "medium", "why": "x" * 400,
                                  "age_h": 0.1, "guess": {}}})
    text = mt.frame(_model(long_state), NOW, color=False)
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())
    rows = _rows(_model(long_state))
    assert all(len(r) <= mt.MAX_WIDTH for r in rows)


def test_no_color_env_and_non_tty_are_plain(monkeypatch):
    spec = importlib.util.spec_from_file_location("map_view", ROOT / "tools" / "map_view.py")
    mv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mv)

    class Tty:
        def isatty(self):
            return True

    monkeypatch.setenv("NO_COLOR", "1")
    assert mv.colour_wanted(False, Tty()) is False
    monkeypatch.delenv("NO_COLOR")
    assert mv.colour_wanted(True, Tty()) is False
    assert mv.colour_wanted(False, Tty()) is True


def test_site_files_load_and_missing_site_is_unknown(tmp_path):
    model = mt.model_from_site(str(tmp_path / "absent"), NOW)
    assert model["sprites"] == []
    text = mt.frame(model, NOW)
    assert "Map UNKNOWN" in text and "Best guess UNKNOWN" in text


def test_phone_row_age_counts_from_collector_time(tmp_path):
    path = tmp_path / "phones.jsonl"
    path.write_text(json.dumps({"t": NOW.timestamp() - 100,
                                "redmi10": {"status": "ok", "age_s": 4.0}}) + "\n")
    phone = mt.read_phone_row(str(path))
    assert phone["age_s"] == 4.0 and phone["collector_t"] == NOW.timestamp() - 100
    model = _model(_state(FRESH_ILYA), phone=phone)
    assert any("phone Redmi10" in s and "104 s" in s for s in model["status"])


def test_note3_body_app_silence_is_named_on_the_map(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 100,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"body_app": {"status": "silent",
                                  "reason": "Note3 body-app stream silent 50.5 days (light and RSSI)"}}}
    path.write_text(json.dumps(row) + "\n")
    phone = mt.read_phone_row(str(path))
    assert phone["note3_body_app"]["status"] == "silent"
    model = _model(_state(FRESH_ILYA), phone=phone)
    assert any("phone Note3 body app silent" in s and "50.5 days" in s for s in model["status"])


def test_note3_silent_app_line_separates_fresh_sampler_row(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 10,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"status": "ok", "age_s": 14.0,
                     "body_app": {"status": "silent", "app_state_unknown": True,
                                  "reason": "Note3 body-app stream silent 50.5 days (light and RSSI)"}}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)), now=NOW)
    assert any("phone Note3 body app silent (app state UNKNOWN)" in s and
               "adb sampler row 24 s old" in s for s in model["status"])


def test_note3_failed_adb_sampler_row_is_named_unknown(tmp_path):
    # Live 2026-12-22: a fresh adb-failure row (collector status unknown) beside
    # the silent body app printed only "sampler row N s old", which reads as a
    # working second path; the map must say the row carries no reading and why.
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 10,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"status": "unknown", "age_s": 14.0,
                     "reason": "Note3 sampler row unknown: adb: adb rc=1: adb: device 'abc' not found",
                     "body_app": {"status": "silent", "app_state_unknown": False,
                                  "reason": "Note3 body-app stream silent 15.0 h (light and RSSI)"}}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)), now=NOW)
    line = next(s for s in model["status"] if s.startswith("phone Note3 body app silent"))
    assert "adb sampler tried 24 s ago: UNKNOWN (adb: adb rc=1: adb: device 'abc' not found)" in line, line


def test_note3_body_app_line_names_unknown_app_state(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 100,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"body_app": {"status": "silent", "app_state_unknown": True,
                                  "reason": "Note3 body-app stream silent 52.0 days (light and RSSI)"}}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)))
    assert any("phone Note3 body app silent (app state UNKNOWN)" in s and
               "52.0 days" in s for s in model["status"])


def test_note3_body_app_ok_when_not_silent(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 100,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"body_app": {"status": "ok"}}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)))
    assert any("phone Note3 body app ok" in s for s in model["status"])


def test_note3_body_app_live_line_names_receipt_age(tmp_path):
    # Live shape 2026-12-16 02:42Z: collector emits status "live" with
    # per-channel receipt_age_s; the line person reads said bare "ok"
    # (no freshness) while the silent branch names age+reason. Worst
    # receipt age aged by collector lag (100s here + 2.5s = 102s).
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 100,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"body_app": {"status": "live", "app_state_unknown": False,
                                  "receipt_age_s": {"light": 2.5,
                                                     "wifi_link_rssi": 2.5}}}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)))
    assert any("phone Note3 body app live (receipt 102 s old)" in s
               for s in model["status"]), model["status"]


def test_note3_body_app_line_absent_without_phone_row():
    model = _model(_state(FRESH_ILYA), phone=None)
    assert not any("phone Note3 body app" in s for s in model["status"])


def test_note3_body_app_is_unknown_when_the_phone_row_lacks_an_app_block(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp() - 100,
           "redmi10": {"status": "ok", "age_s": 4.0},
           "note3": {"age_s": 7.0, "status": "ok"}}
    path.write_text(json.dumps(row) + "\n")
    model = _model(_state(FRESH_ILYA), phone=mt.read_phone_row(str(path)))
    assert any("phone Note3 body app UNKNOWN" in s for s in model["status"])
    assert not any(s == "phone Note3 body app ok" for s in model["status"])

def _write_discovery(site, observations):
    path = Path(site) / "discovery" / "latest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    # The producer's real shape: one JSON document with an observations list.
    path.write_text(json.dumps({"created": "2026-11-13T23:49:00Z",
                                "observations": observations}), encoding="utf-8")
    return path


def test_peer_delivery_clause_names_present_but_not_sending():
    obs = {"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "present-not-sending",
           "peer_online": True, "peer_active": True, "delivery_age_seconds": 92019}
    clause = mt.peer_delivery_clause(obs)
    assert "peer online" in clause and "no delivery for 25.6h" in clause
    assert "present but not sending" in clause and "broken path and silent app" in clause


def test_peer_delivery_clause_names_offline_peer_without_claiming_why():
    # The tailnet report says offline; whether the phone is off, on another
    # network or unreachable from here is not established by this reading.
    obs = {"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "peer-absent",
           "peer_online": False, "delivery_age_seconds": 500}
    assert mt.peer_delivery_clause(obs) == \
        "; peer offline: off tailnet or unreachable"


def test_peer_delivery_clause_is_empty_for_unknown_or_unusable_reading():
    # UNKNOWN means the peer state could not be read: the line must not then
    # claim the phone is absent or present.
    assert mt.peer_delivery_clause(None) == ""
    assert mt.peer_delivery_clause({"id": mt.PEER_DELIVERY_OBS, "state": "unknown",
                                    "reason": "peer-state-unavailable"}) == ""
    assert mt.peer_delivery_clause({"id": mt.PEER_DELIVERY_OBS, "state": "verified",
                                    "verdict": "present-not-sending"}) == ""
    assert mt.peer_delivery_clause({"id": mt.PEER_DELIVERY_OBS, "state": "verified",
                                    "verdict": 7, "delivery_age_seconds": 60}) == ""


def test_gap_text_bands_like_age_text():
    # A 30 s gap used to render "0 min"; the day band moved 24 h -> 48 h so
    # a 30 h silence reads 30.0h beside _age_text's 30 h, not 1.3d.
    assert mt._gap_text(30) == "30 s"
    assert mt._gap_text(119) == "119 s"
    assert mt._gap_text(120) == "2 min"
    assert mt._gap_text(3600) == "60 min"
    assert mt._gap_text(5 * 3600) == "5.0h"
    assert mt._gap_text(30 * 3600) == "30.0h"
    assert mt._gap_text(48 * 3600) == "2.0d"
    assert mt._gap_text(2 * 86400) == "2.0d"
    assert mt._age_text(30 * 3600) == "30 h"

def test_person_line_bands_dated_label_age_at_48h():
    # The dated branch used to read a 10 h label as "0.4d ago"; the undated
    # branch already banded at 48 h.
    for age_h, want in ((10.0, "10.0h ago"), (47.9, "47.9h ago"),
                        (48.0, "2.0d ago"), (758.0, "31.6d ago")):
        mk = {"room": "bedroom", "confidence": "UNKNOWN", "age_h": age_h,
              "label_utc": "2026-12-11T13:39Z",
              "guess": {"room": "bedroom", "confidence": 0.4}}
        m = {"person": {"ilya": {"kind": "guess", "room": "bedroom",
                                 "marker": mk, "guess": mk["guess"]}}}
        assert want in mt._person_line("ilya", m), want


def test_person_line_date_only_label_matches_the_dated_guess_wording():
    # Review of release ba60db70 (minor): the dated branch dropped "on" from
    # the guess clause, but a marker carrying only label_utc still said
    # "on <date>". No test had a marker without age_h, so the branch was
    # unexercised. One legend, one wording; the ghost line keeps "label on".
    mk = {"room": "bedroom", "confidence": "UNKNOWN",
          "label_utc": "2026-11-11T13:39Z",
          "guess": {"room": "bedroom", "confidence": 0.4}}
    for kind, want, unwant in (
            ("guess", "last label bedroom 2026-11-11", "on 2026-11-11"),
            ("ghost", "last known bedroom (label on 2026-11-11)", None)):
        m = {"person": {"ilya": {"kind": kind, "room": "bedroom",
                                 "marker": mk, "guess": mk["guess"]}}}
        line = mt._person_line("ilya", m)
        assert want in line, line
        if unwant:
            assert unwant not in line, line


def test_read_peer_delivery_reads_the_document_and_keeps_the_last_match(tmp_path):
    doc = tmp_path / "latest.json"
    doc.write_text(json.dumps({"observations": [
        {"id": mt.PEER_DELIVERY_OBS, "state": "unknown"},
        {"id": "command.git", "state": "available"},
        {"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "delivering"},
        "[1, 2]",
    ]}), encoding="utf-8")
    assert mt.read_peer_delivery(str(doc))["verdict"] == "delivering"
    # An older per-line snapshot is read too; garbage lines are skipped.
    lines = tmp_path / "per-line.json"
    lines.write_text("\n".join([
        "{not json sense.body.redmi10.peer-delivery",
        json.dumps({"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "peer-absent"}),
        json.dumps({"id": "command.git", "state": "available"}),
    ]) + "\n", encoding="utf-8")
    assert mt.read_peer_delivery(str(lines))["verdict"] == "peer-absent"
    assert mt.read_peer_delivery(str(tmp_path / "absent.json")) is None
    broken = tmp_path / "broken.json"
    broken.write_text('{"observations": [', encoding="utf-8")
    assert mt.read_peer_delivery(str(broken)) is None


def test_phone_line_carries_peer_verdict_when_discovery_has_it(tmp_path):
    site = tmp_path / "site"
    t = NOW.timestamp()
    _write_phones(site, [{"t": t - 100, "redmi10": {"status": "stale", "age_s": 92019}}])
    _write_discovery(site, [{"id": mt.PEER_DELIVERY_OBS, "state": "verified",
                             "verdict": "present-not-sending", "peer_online": True,
                             "delivery_age_seconds": 92019}])
    model = mt.model_from_site(str(site), NOW)
    line = next(s for s in model["status"] if s.startswith("phone Redmi10 ["))
    assert "present but not sending" in line


def test_phone_line_has_no_peer_clause_without_a_reading(tmp_path):
    site = tmp_path / "site"
    _write_phones(site, [{"t": NOW.timestamp() - 100, "redmi10": {"status": "stale", "age_s": 4}}])
    model = mt.model_from_site(str(site), NOW)
    line = next(s for s in model["status"] if s.startswith("phone Redmi10 ["))
    assert "peer" not in line


def test_spool_overflow_clause_names_phone_side_loss_with_its_time():
    obs = {"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "present-not-sending",
           "peer_online": True, "delivery_age_seconds": 92019,
           "spool_overflow": {"dropped_rows": 777032, "collected_epoch_s": 1796826942,
                              "policy": "oldest"}}
    clause = mt.spool_overflow_clause(obs)
    # The record is one moment, not a rate: it names when, and does not claim
    # the overflow caused the silence.
    assert "spool lost 777032 rows 12-09 14:35Z" in clause
    assert "oldest-first; not the cause" in clause


def test_spool_overflow_clause_is_silent_without_a_usable_record():
    base = {"id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "present-not-sending",
            "peer_online": True, "delivery_age_seconds": 60}
    assert mt.spool_overflow_clause(base) == ""
    assert mt.spool_overflow_clause(None) == ""
    assert mt.spool_overflow_clause(dict(base, state="unknown", spool_overflow={
        "dropped_rows": 5, "collected_epoch_s": 1})) == ""
    # A zero or malformed count is no evidence of loss, never "0 rows lost".
    assert mt.spool_overflow_clause(dict(base, spool_overflow={
        "dropped_rows": 0, "collected_epoch_s": 1})) == ""
    assert mt.spool_overflow_clause(dict(base, spool_overflow={
        "dropped_rows": True, "collected_epoch_s": 1})) == ""


def test_phone_stability_counts_drops_and_fresh_rows():
    t = NOW.timestamp()
    rows = [{"t": t - 600 + i * 100, "redmi10": {"status": s}}
            for i, s in enumerate(["ok", "ok", "stale", "ok", "unknown", "ok"])]
    assert mt.phone_stability(rows, NOW) == (2, 4, 6)
    assert mt.phone_stability(rows, NOW, window_s=250) == (0, 1, 2)


def test_phone_stability_fails_closed():
    assert mt.phone_stability([], NOW) is None
    old = [{"t": NOW.timestamp() - 1e7, "redmi10": {"status": "ok"}}]
    assert mt.phone_stability(old, NOW) is None
    bad_status = [{"t": NOW.timestamp(), "redmi10": {"status": 3}}]
    assert mt.phone_stability(bad_status, NOW) is None
    bad_time = [{"t": "yesterday", "redmi10": {"status": "ok"}}]
    assert mt.phone_stability(bad_time, NOW) is None


def test_phone_outage_runs_measure_blocks_not_rows():
    base = NOW.timestamp() - 6 * 3600
    rows = [
        {"t": base, "redmi10": {"status": "ok"}},
        {"t": base + 600, "redmi10": {"status": "stale"}},
        {"t": base + 7800, "redmi10": {"status": "unknown"}},
        {"t": base + 9000, "redmi10": {"status": "ok"}},
        {"t": base + 9600, "redmi10": {"status": "stale"}},
        {"t": base + 10200, "redmi10": {"status": "ok"}},
    ]
    runs = mt.phone_outage_runs(rows, NOW)
    assert [(r["n"], r["end"] - r["start"], r["ongoing"], r["last_ok"]) for r in runs] == [
        (2, 7200, False, base), (1, 0, False, base + 9000)]


def test_phone_outage_line_names_longest_block_and_ongoing(tmp_path):
    base = NOW.timestamp() - 6 * 3600
    rows = [
        {"t": base, "redmi10": {"status": "ok"}},
        {"t": base + 600, "redmi10": {"status": "stale"}},
        {"t": base + 7800, "redmi10": {"status": "unknown"}},
        {"t": base + 9000, "redmi10": {"status": "ok"}},
    ]
    path = _write_phones(tmp_path, rows)
    line = mt.phone_outage_line(str(tmp_path), NOW)
    assert line == ("phone outages: 1 non-ok runs in 7d, 1 observed spans over 1 h; "
                    "longest observed span at least 2.0 h "
                    "(11-13 18:00Z -> 11-13 20:00Z)")
    rows.append({"t": base + 9600, "redmi10": {"status": "stale"}})
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert mt.phone_outage_line(str(tmp_path), NOW).endswith(
        "current silence at least 3.5h (last ok sample 11-13 20:20Z; "
        "first non-ok row 11-13 20:30Z)")

def test_phone_outage_line_onset_is_last_ok_not_first_non_ok(tmp_path):
    t = NOW.timestamp()
    first_non_ok = t - 3 * 3600 - 600
    for site, last_ok, expected in (
            ("near", first_non_ok - 1800,
             "current silence at least 3.7h (last ok sample 11-13 20:10Z; "
             "first non-ok row 11-13 20:40Z)"),
            ("far", first_non_ok - 3600,
             "current silence at least 4.2h (last ok sample 11-13 19:40Z; "
             "first non-ok row 11-13 20:40Z)")):
        _write_phones(tmp_path / site, [
            {"t": last_ok, "redmi10": {"status": "ok"}},
            {"t": first_non_ok, "redmi10": {"status": "stale"}},
        ])
        line = mt.phone_outage_line(str(tmp_path / site), NOW)
        assert expected in line, (site, line)


def test_phone_outage_line_without_ok_sample_is_lower_bound(tmp_path):
    t = NOW.timestamp()
    _write_phones(tmp_path, [
        {"t": t - 1800, "redmi10": {"status": "stale"}},
        {"t": t + 600, "redmi10": {"status": "stale"}},  # future-dated: ignored
    ])
    line = mt.phone_outage_line(str(tmp_path), NOW)
    assert ("current non-ok run at least 30 min (from first non-ok row 11-13 23:20Z; "
            "no ok sample in 7d)") in line


def _write_phones(site, rows):
    path = Path(site) / "spatial" / "work" / "household" / "phones.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def test_phone_outage_line_distinguishes_block_from_equal_share(tmp_path):
    t = NOW.timestamp()
    blocky = [{"t": t - 13800 + i * 600,
               "redmi10": {"status": "stale" if i < 12 else "ok"}} for i in range(24)]
    spread = [{"t": t - 13800 + i * 600,
               "redmi10": {"status": "stale" if i % 2 else "ok"}} for i in range(24)]
    assert mt.phone_stability(blocky, NOW)[1:] == mt.phone_stability(spread, NOW)[1:]
    block_site, spread_site = tmp_path / "blocky", tmp_path / "spread"
    _write_phones(block_site, blocky)
    _write_phones(spread_site, spread)
    line_block = mt.phone_outage_line(str(block_site), NOW)
    line_spread = mt.phone_outage_line(str(spread_site), NOW)
    assert "1 non-ok runs" in line_block and "longest observed span at least 1.8 h" in line_block
    assert "12 non-ok runs" in line_spread and "0 observed spans over 1 h" in line_spread


def test_phone_outage_span_bands_to_days_beyond_two_days(tmp_path):
    t = NOW.timestamp()
    # 3-day longest block: days beside the banded silence tail, not `72.0 h`.
    _write_phones(tmp_path, [
        {"t": t - 4 * 86400, "redmi10": {"status": "ok"}},
        {"t": t - 4 * 86400 + 600, "redmi10": {"status": "stale"}},
        {"t": t - 86400, "redmi10": {"status": "stale"}},
        {"t": t - 3600, "redmi10": {"status": "ok"}},
    ])
    line = mt.phone_outage_line(str(tmp_path), NOW)
    assert "longest observed span at least 3.0d" in line, line


def test_phone_outage_line_fails_closed(tmp_path):
    assert mt.phone_outage_runs([], NOW) is None
    assert mt.phone_outage_runs([{"t": NOW.timestamp() - 1e7,
                                  "redmi10": {"status": "stale"}}], NOW) is None
    assert mt.phone_outage_runs([{"t": NOW.timestamp(),
                                  "redmi10": {"status": 3}}], NOW) is None
    assert mt.phone_outage_runs([{"t": "yesterday",
                                  "redmi10": {"status": "stale"}}], NOW) is None
    assert mt.phone_outage_line(str(tmp_path / "absent"), NOW).startswith("phone outages UNKNOWN")
    assert mt.phone_outage_line(str(_write_site_with_ok(tmp_path)), NOW) == \
        "phone outages: none in 7d (all collector rows ok)"


def test_phone_accel_line_names_missing_channel_beside_ok_stream():
    # The collector stream row can be ok while the accelerometer inside it is stale;
    # the line must say so instead of letting "status ok" hide the gap.
    import mishe_tauftauf.redmi10_accel as ra
    orig = ra.read_redmi10_accel_coverage
    ra.read_redmi10_accel_coverage = lambda **kw: {
        "state": "unknown", "sample": "acceleration stale: newest valid row 400s old; window=3h covered_bins=0/18 coverage=0% longest_gap=180min"}
    try:
        line = mt.phone_accel_line("/nonexistent-site", datetime.datetime.now(UTC))
    finally:
        ra.read_redmi10_accel_coverage = orig
    assert line.startswith("phone Redmi10 acceleration UNKNOWN (")


def test_phone_accel_line_fresh_when_reader_verifies():
    import mishe_tauftauf.redmi10_accel as ra
    orig = ra.read_redmi10_accel_coverage
    ra.read_redmi10_accel_coverage = lambda **kw: {
        "state": "verified", "sample": "acceleration fresh row_age=3s; window=3h covered_bins=18/18 coverage=100% longest_gap=0min"}
    try:
        line = mt.phone_accel_line("/nonexistent-site", NOW)
    finally:
        ra.read_redmi10_accel_coverage = orig
    assert line.startswith("phone Redmi10 acceleration fresh (row_age=3s;")


def test_phone_accel_line_reader_failure_is_unknown_not_silence():
    import mishe_tauftauf.redmi10_accel as ra
    orig = ra.read_redmi10_accel_coverage
    def boom(**kw):
        raise RuntimeError("log gone")
    ra.read_redmi10_accel_coverage = boom
    try:
        line = mt.phone_accel_line("/nonexistent-site", NOW)
    finally:
        ra.read_redmi10_accel_coverage = orig
    assert line.startswith("phone Redmi10 acceleration UNKNOWN (accel reader failed: RuntimeError)")


def _write_site_with_ok(site):
    _write_phones(site, [{"t": NOW.timestamp(), "redmi10": {"status": "ok"}}])
    return site


def test_phone_outage_run_at_window_edge_is_marked_not_counted():
    t = NOW.timestamp()
    edge = t - 7 * 24 * 3600
    rows = [
        {"t": edge, "redmi10": {"status": "stale"}},          # non-ok at the window's oldest row
        {"t": edge + 600, "redmi10": {"status": "unknown"}},
        {"t": edge + 1200, "redmi10": {"status": "ok"}},
        {"t": edge + 1800, "redmi10": {"status": "stale"}},   # onset inside the window
        {"t": edge + 2400, "redmi10": {"status": "ok"}},
    ]
    runs = mt.phone_outage_runs(rows, NOW, window_s=7 * 24 * 3600)
    assert [r["open_at_start"] for r in runs] == [True, False]
    assert mt.phone_stability(rows, NOW)[0] == 1   # only the inside onset is a drop


def test_phone_outage_line_names_the_edge_run_the_drop_count_misses(tmp_path):
    t = NOW.timestamp()
    edge = t - 7 * 24 * 3600
    _write_phones(tmp_path, [
        {"t": edge - 1200, "redmi10": {"status": "ok"}},       # outside the window
        {"t": edge, "redmi10": {"status": "stale"}},
        {"t": edge + 600, "redmi10": {"status": "stale"}},
        {"t": edge + 1200, "redmi10": {"status": "ok"}},
    ])
    line = mt.phone_outage_line(str(tmp_path), NOW)
    assert ("oldest one was already non-ok at the 7d window edge (from 11-06 23:50Z), "
            "so the drop count is 1 short") in line


def test_phone_outage_line_is_silent_when_no_run_starts_at_the_edge(tmp_path):
    t = NOW.timestamp()
    _write_phones(tmp_path, [
        {"t": t - 600, "redmi10": {"status": "ok"}},
        {"t": t - 500, "redmi10": {"status": "stale"}},
        {"t": t - 400, "redmi10": {"status": "ok"}},
    ])
    assert "window edge" not in mt.phone_outage_line(str(tmp_path), NOW)


def test_model_from_site_adds_phone_history_line(tmp_path):
    path = tmp_path / "phones.jsonl"
    rows = [{"t": NOW.timestamp() - 300 + i * 100, "redmi10": {"status": s, "age_s": 4.0}}
            for i, s in enumerate(["ok", "stale", "ok"])]
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    model = mt.model_from_site(str(tmp_path / "absent"), NOW, phone_path=str(path))
    assert any("Redmi10 current-to-unavailable 1 time in 7d" in s
               for s in model["status"])
    assert any("phone Redmi10" in s and "newest row" in s for s in model["status"])


def test_model_from_site_labels_corrected_redmi_age_and_stamp_lag(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp(), "redmi10": {
        "status": "ok", "age_s": 2.5, "raw_age_s": 333.8, "phone_stamp_lag_s": 330.6}}
    path.write_text(json.dumps(row) + "\n")

    model = mt.model_from_site(str(tmp_path / "absent"), NOW, phone_path=str(path))

    line = next(s for s in model["status"] if s.startswith("phone Redmi10"))
    assert "host-corrected" in line
    assert "phone stamp 331 s behind host" in line


def test_model_from_site_does_not_claim_correction_without_lag_evidence(tmp_path):
    path = tmp_path / "phones.jsonl"
    row = {"t": NOW.timestamp(), "redmi10": {"status": "unknown", "age_s": 333.8}}
    path.write_text(json.dumps(row) + "\n")

    model = mt.model_from_site(str(tmp_path / "absent"), NOW, phone_path=str(path))

    line = next(s for s in model["status"] if s.startswith("phone Redmi10"))
    assert "status unknown" in line
    assert "host-corrected" not in line


def test_model_from_site_phone_history_unknown_when_missing(tmp_path):
    model = mt.model_from_site(str(tmp_path / "absent"), NOW,
                               phone_path=str(tmp_path / "absent.jsonl"))
    assert any(s.startswith("phone history UNKNOWN") for s in model["status"])


def _stale_phone_site(tmp_path, device_row):
    """Stale Redmi10 row, peer-absent discovery reading, and one network-devices row."""
    site = tmp_path
    (site / "network").mkdir(parents=True, exist_ok=True)
    (site / "network" / "devices.jsonl").write_text(json.dumps(device_row) + "\n")
    (site / "discovery").mkdir(parents=True, exist_ok=True)
    (site / "discovery" / "latest.json").write_text(json.dumps({"observations": [{
        "id": mt.PEER_DELIVERY_OBS, "state": "verified", "verdict": "peer-absent",
        "peer_online": False, "delivery_age_seconds": 90000}]}))
    phones = site / "spatial" / "work" / "household" / "phones.jsonl"
    phones.parent.mkdir(parents=True, exist_ok=True)
    phones.write_text(json.dumps({"t": NOW.timestamp(), "redmi10": {
        "status": "stale", "age_s": 86400.0}}) + "\n")
    return site


def test_model_from_site_stale_phone_names_home_wifi_beside_peer_offline(tmp_path):
    site = _stale_phone_site(tmp_path, {
        "at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "devices": {"Redmi-10": {"wifi": "ASSOCIATED", "radio": "5 GHz -31 dBm"}}})
    model = mt.model_from_site(str(site), NOW)
    line = next(s for s in model["status"] if s.startswith("phone Redmi10"))
    assert line.endswith("; peer offline: off tailnet or unreachable; on Wi-Fi 5 GHz -31 dBm")


def test_model_from_site_stale_phone_has_no_wifi_clause_when_devices_row_is_stale(tmp_path):
    site = _stale_phone_site(tmp_path, {
        "at": (NOW - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "devices": {"Redmi-10": {"wifi": "ASSOCIATED", "radio": "5 GHz -31 dBm"}}})
    model = mt.model_from_site(str(site), NOW)
    line = next(s for s in model["status"] if s.startswith("phone Redmi10"))
    assert "on Wi-Fi" not in line

def _night_curves(bedroom_buckets=()):
    daylight = {"rooms": {"living room": {"hours": {
        "21": {"median_luma": 114.0, "samples": 477},
        "03": {"median_luma": 16.0, "samples": 523},
        "11": {"median_luma": 128.5, "samples": 402},
    }}}}
    activity = {"rooms": {"living room": {"buckets": [
        {"utc": "21:00Z", "activity": 0.005},
        {"utc": "03:00Z", "activity": 0.002},
        {"utc": "11:00Z", "activity": 0.010},
    ]}}}
    if bedroom_buckets:
        activity["rooms"]["bedroom"] = {"buckets": list(bedroom_buckets)}
    return daylight, activity


def _night_state(evidence="night prior 21-05 UTC (assumed local night); last label: ghost"):
    markers = _state(FRESH_ILYA)["markers"]
    markers["ilya"]["guess"]["evidence"] = evidence
    return {"markers": markers}


def test_night_prior_line_counts_a_dark_hour_inside_the_window():
    # 21Z is lamp-lit and 11Z is sunny, but the darkest hour (03Z) is inside 21-05Z:
    # the window holds and must not be called unvalidated for its bright start.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.002" in line
    assert "window mean luma" in line
    # Only 21Z and 03Z are in both curves here; the line must say so rather than imply all 8.
    assert "(scored 2 of 8 window hours)" in line
    # Luma is the living-room camera's alone; the line must not read as the whole house.
    assert "(living-room)" in line


def test_night_prior_scope_survives_the_first_wrapped_row():
    # The pane reserves only the night prior's FIRST wrapped row (3-row derived budget at
    # the live 2026-12-13 03:34Z shape), so the one-camera scope must sit inside it.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    first = textwrap.wrap(line, mt.MAX_WIDTH, subsequent_indent="  ")[0]
    assert "(living-room)" in first


def test_night_prior_line_names_the_quietest_hour_apart_from_the_darkest():
    # Live 2026-12-13: darkest 03Z (luma 16.0) but quietest 04Z (activity 0.0015 vs 0.0016
    # at 03Z). One hour's luma beside the activity read as if that hour were both, so
    # each minimum is labelled with its own hour.
    daylight, activity = _night_curves()
    daylight["rooms"]["living room"]["hours"]["04"] = {"median_luma": 17.7, "samples": 400}
    activity["rooms"]["living room"]["buckets"].append({"utc": "04:00Z", "activity": 0.001})
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "; quietest 04Z activity 0.001" in line


def test_night_prior_line_names_the_hours_tied_with_the_crowned_minimum():
    # Live 2026-12-13 08:59Z: window luma 03Z 16.0, 04Z 17.6, 02Z 18.2, and from the raw
    # frames the darkest hour was 03Z on 16 of 37 days, 02Z on 11, 04Z on 10. One median
    # crowned one hour; the near-tie must be visible so it does not read as a per-night fact.
    daylight, activity = _night_curves()
    daylight["rooms"]["living room"]["hours"]["04"] = {"median_luma": 17.6, "samples": 400}
    daylight["rooms"]["living room"]["hours"]["02"] = {"median_luma": 18.2, "samples": 400}
    daylight["rooms"]["living room"]["hours"]["22"] = {"median_luma": 60.0, "samples": 400}
    activity["rooms"]["living room"]["buckets"].extend(
        [{"utc": "02:00Z", "activity": 0.004}, {"utc": "04:00Z", "activity": 0.004}])
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "; darkest near-ties, 02/04Z 18" in line
    # 22Z (60) is far above the minimum and must not be folded into the tie.
    assert "22Z" not in line.split("; quietest")[0].split("luma")[1]


def test_night_prior_line_says_nothing_extra_when_the_crown_is_clear():
    # Hours well above the minimum keep the plain one-hour form: a tie clause that always
    # appeared would be noise, and the fixture's 21Z (114) is far from 03Z (16).
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "03Z luma 16 (living-room); quietest" in line


def test_tie_hours_lists_nearest_first_caps_at_three_and_shows_each_value_on_a_spread():
    # Sorted by value, not hour: with the cap, the third hour shown is the nearest, not the
    # earliest by clock (05Z at 18.2 before 00Z at 18.4). The shown hours round to two
    # different values, so each carries its own and the cap cannot hide the lower one.
    values = {2: 18.0, 3: 16.0, 4: 17.0, 0: 18.4, 5: 18.2}
    assert mt._tie_hours(values, sorted(values), 3) == ", 02Z 18/04Z 17/05Z 18+1"
    # One shared value reads as a range of hours when every shown hour rounds to it.
    assert mt._tie_hours({3: 16.0, 2: 17.6, 4: 18.2}, [2, 3, 4], 3) == ", 02/04Z 18"
    # A zero minimum has no share: only exact zeros tie with it.
    assert mt._tie_hours({3: 0.0, 4: 0.2}, [3, 4], 3) == ""
    assert mt._tie_hours({3: 0.0, 4: 0.0}, [3, 4], 3) == ", 04Z 0"


def test_night_prior_line_names_an_hour_fed_by_one_room():
    # The quietest hour's buckets came from the living room alone: the depth may be that
    # room's quiet, not the apartment's, so the line must say which room it rests on.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "quietest 03Z activity 0.002; 03Z activity from living room only" in line
    # A bedroom bucket at the same hour makes it pooled, and the note goes away.
    daylight, activity = _night_curves(bedroom_buckets=[{"utc": "03:15Z", "activity": 0.004}])
    assert "activity from" not in mt._night_prior_text(daylight, 60, activity, 60, _night_state())


def test_night_prior_line_counts_window_hours_fed_by_one_room():
    # Both scored hours (21Z, 03Z) are living-room only: the line says so for the window.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "; 2 of 2 scored window hours rest on one room only" in line
    # A bedroom bucket at 03Z pools that hour; only 21Z still rests on one room.
    daylight, activity = _night_curves(bedroom_buckets=[{"utc": "03:15Z", "activity": 0.004}])
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "; 1 of 2 scored window hours rest on one room only" in line
    assert "03Z activity from" not in line


def test_night_prior_line_names_the_room_that_dominates_the_quiet_hour():
    # The pooled median weights every row equally. Live 04Z: 144 living-room rows against
    # 15 bedroom ones, pooled median 0.0015 while the bedroom's own was 0.0183; weighting
    # rooms equally makes 03Z the quietest hour instead. A reader must see whose rows the
    # quiet hour mostly is, or take one reachable camera's quiet for the apartment's.
    daylight, activity = _night_curves(bedroom_buckets=[{"utc": "03:15Z", "activity": 0.9}])
    activity["rooms"]["living room"]["buckets"].extend(
        {"utc": "03:%02dZ" % minute, "activity": 0.001} for minute in (20, 40, 50))
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "quietest 03Z activity 0.001; only 5 above-dim rows there (pooled median; 80% living room)" in line


def test_night_prior_exposure_is_silent_when_rows_are_balanced():
    # Two rows each: neither room wrote more than half, so the pooled median is not one
    # room's median and no share is claimed.
    daylight, activity = _night_curves()
    activity["rooms"]["bedroom"] = {"buckets": [
        {"utc": "03:15Z", "activity": 0.5}, {"utc": "03:45Z", "activity": 0.5},
        {"utc": "21:15Z", "activity": 0.5}, {"utc": "21:45Z", "activity": 0.5},
    ]}
    activity["rooms"]["living room"]["buckets"].append({"utc": "03:30Z", "activity": 0.001})
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "pooled median" not in line


def test_night_prior_exposure_is_silent_for_a_one_room_hour():
    # A one-room hour already reads "from ... only"; a second share clause would repeat it.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "03Z activity from living room only" in line
    assert "pooled median" not in line


def test_night_prior_line_names_bedroom_unavailable_share():
    # Live priors artifact: 173 of 293 bedroom night hours had no usable frame.
    # The pane reserves this line's first rows while the learned-prior line is
    # cut whole, so the share must ride here or the reader never sees that the
    # bedroom's night evidence is a survivor sample.
    daylight, activity = _night_curves(bedroom_buckets=[{"utc": "03:15Z", "activity": 0.9}])
    activity["rooms"]["living room"]["buckets"].extend(
        {"utc": "03:%02dZ" % minute, "activity": 0.001} for minute in (20, 40, 50))
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state(),
                                bedroom_unavail="camera 59% unavailable")
    assert "; bedroom camera 59% unavailable" in line
    # Silent by default: an artifact without counts invents no supply claim.
    assert "bedroom 59%" not in mt._night_prior_text(daylight, 60, activity, 60, _night_state())


def test_bedroom_night_unavailable_reads_the_priors_counts():
    assert mt._bedroom_night_unavailable(
        {"room_hours": {"bedroom": {"night": 293, "night_unavailable": 173}}}) == \
        "camera 59% no usable frame"
    assert mt._bedroom_night_unavailable(
        {"room_hours": {"bedroom": {"night": 293, "night_unavailable": 0}}}) == ""
    assert mt._bedroom_night_unavailable({}) == ""
    assert mt._bedroom_night_unavailable(None) == ""


def test_night_prior_quietest_hour_ignores_floor_luma_rows():
    # Live 04Z had 101 of 161 rows at floor luma, all near zero, so it was crowned by dim
    # share rather than quiet. A dark hour full of floor rows must not outrank a lit hour.
    daylight, activity = _night_curves()
    daylight["rooms"]["living room"]["hours"]["04"] = {"median_luma": 17.6, "samples": 400}
    activity["rooms"]["living room"]["buckets"].extend([
        {"utc": "04:%02dZ" % minute, "activity": 0.0001, "mean_luma": 8.0}
        for minute in (0, 15, 30)])
    activity["rooms"]["living room"]["buckets"].append(
        {"utc": "04:45Z", "activity": 0.0500, "mean_luma": 60.0})
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "quietest 03Z activity 0.002" in line


def test_night_prior_names_a_quiet_hour_resting_on_few_above_dim_rows():
    # Few lit rows are not a rhythm: the crowned hour says how thin its evidence is.
    daylight, activity = _night_curves()
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "03Z activity from living room only; only 1 above-dim rows there" in line
    # Enough lit rows at that hour and the thin clause goes away.
    activity["rooms"]["living room"]["buckets"].extend(
        {"utc": "03:%02dZ" % minute, "activity": 0.003}
        for minute in range(mt.NIGHT_MIN_QUIET_ROWS - 1))
    line = mt._night_prior_text(daylight, 60, activity, 60, _night_state())
    assert "above-dim rows" not in line


def test_activity_by_hour_counts_rows_per_room():
    # rows is the exposure evidence the night prior reads; a null activity row is not a row
    # of usable activity and must not be counted.
    _daylight, activity = _night_curves(bedroom_buckets=[
        {"utc": "03:15Z", "activity": 0.004}, {"utc": "03:45Z", "activity": None}])
    acts, sources, rows, counted = mt._activity_by_hour(activity)
    assert sources[3] == frozenset({"living room", "bedroom"})
    assert rows[3] == {"living room": 1, "bedroom": 1}
    assert acts[3] == 0.003  # median of [0.002, 0.004]
    assert counted[3] == 2
    assert mt._activity_by_hour(None) == ({}, {}, {}, {})


def test_activity_by_hour_leaves_floor_luma_rows_out_of_the_median():
    # A floor-luma bucket still carries a number, but motion is unmeasurable there and the
    # number sits at the sensor floor: counted as exposure, never as quiet evidence.
    _daylight, activity = _night_curves()
    activity["rooms"]["living room"]["buckets"].extend([
        {"utc": "04:00Z", "activity": 0.0001, "mean_luma": 5.0},
        {"utc": "04:15Z", "activity": 0.0001, "mean_luma": 6.0},
        {"utc": "04:30Z", "activity": 0.0500, "mean_luma": 60.0}])
    acts, _sources, rows, counted = mt._activity_by_hour(activity)
    assert acts[4] == 0.05
    assert counted[4] == 1
    assert rows[4] == {"living room": 3}


def test_night_prior_line_reports_dark_hour_outside_the_window():
    daylight, activity = _night_curves()
    daylight["rooms"]["living room"]["hours"]["11"]["median_luma"] = 5.0
    activity["rooms"]["living room"]["buckets"][2]["activity"] = 0.001
    line = mt._night_prior_text(daylight, 60, activity, 60, None)
    assert "night prior 21-05Z is unvalidated" in line
    assert "darkest hour 11Z (luma 5)" in line
    assert "quietest 11Z (activity 0.001)" in line


def test_night_prior_line_fails_closed():
    daylight, activity = _night_curves()
    assert "timing UNKNOWN" in mt._night_prior_text(daylight, 3600, activity, 60, None)
    assert "timing UNKNOWN" in mt._night_prior_text(None, 60, activity, 60, None)
    assert "timing UNKNOWN" in mt._night_prior_text(daylight, 60, {}, 60, None)
    assert "timing UNKNOWN" in mt._night_prior_text({"rooms": {}}, 60, activity, 60, None)
    bad = _night_state("night prior 22-06 UTC (assumed local night)")
    assert "different window" in mt._night_prior_text(daylight, 60, activity, 60, bad)


def test_missing_site_adds_unknown_night_prior_line(tmp_path):
    model = mt.model_from_site(str(tmp_path / "absent"), NOW)
    assert any(s.startswith("night prior 21-05Z:") and "UNKNOWN" in s for s in model["status"])
    assert "night prior 21-05Z:" in mt.frame(model, NOW)


def _priors_site(tmp_path, largest=5, days=5, adopted=False, aggregate=7,
                 beats=True, generated="2026-11-13T23:00:00+00:00", camera_night_dates=None):
    site = tmp_path / "site"
    path = site / "senses" / "map" / "priors.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    bedroom = {"by_hour_utc": {
        "23": {"heldout_n": largest, "heldout_days": days,
               "p_active": 0.9, "beats_hand_set": beats}},
        "night_gate": {"adopted": adopted, "heldout_n": aggregate, "heldout_days": days}}
    doc = {
        "v": 2,
        "validation": "leave-one-day-out",
        "generated_utc": generated,
        "rooms": {"bedroom": bedroom},
        "room_hours": {"bedroom": {"camera_night_dates": camera_night_dates}},
    }
    path.write_text(json.dumps(doc))
    return str(site), path


def test_learned_prior_line_names_the_camera_supply_ceiling(tmp_path):
    """A short day gate capped by unreachable camera nights is not a weak fit."""
    site, _ = _priors_site(tmp_path, largest=20, days=19, adopted=False, aggregate=67,
                           camera_night_dates=19)
    line = mt.learned_prior_line(site, NOW)
    assert line == ("learned night prior (bedroom): not adopted; night 67h/19d "
                    "(need 20d, camera 19d) — hand-set only")


def test_learned_prior_line_stays_silent_without_a_supply_count(tmp_path):
    """No camera-availability count cannot be turned into a ceiling claim."""
    site, _ = _priors_site(tmp_path, largest=20, days=19, adopted=False, aggregate=63)
    assert "camera" not in mt.learned_prior_line(site, NOW)


def test_supply_ceiling_reads_the_scored_rooms_own_count(tmp_path):
    """The per-room schema keeps the ceiling room-local: another room's blocked
    camera cannot name this room's gate, and a non-integer count stays silent."""
    site, path = _priors_site(tmp_path, largest=20, days=19, adopted=False, aggregate=67,
                              camera_night_dates=19)
    doc = json.loads(path.read_text())
    doc["room_hours"]["living_room"] = {"camera_night_dates": 3}
    path.write_text(json.dumps(doc))
    assert "camera 19d" in mt.learned_prior_line(site, NOW) and "camera 3d" not in mt.learned_prior_line(site, NOW)
    doc["room_hours"]["bedroom"]["camera_night_dates"] = "19"
    path.write_text(json.dumps(doc))
    assert "camera" not in mt.learned_prior_line(site, NOW)


def test_learned_prior_lines_read_the_rooms_own_night_gate(tmp_path):
    """The count and Brier lines must read the bedroom gate, not a removed
    aggregate: a per-room artifact otherwise reads UNKNOWN beside an adopted
    prior in the same pane."""
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.18, brier_hand_set=0.2444)
    doc["rooms"]["living_room"] = {"by_hour_utc": {"2": {"heldout_n": 24, "heldout_days": 24,
                                                          "p_active": 0.1, "beats_hand_set": True}},
                                   "night_gate": {"adopted": True, "heldout_n": 196,
                                                  "heldout_days": 27, "brier_learned": 0.9,
                                                  "brier_hand_set": 0.1}}
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert "night 80h/20d" in line and "196" not in line
    assert mt.learned_prior_brier_line(site, NOW) == (
        "learned Brier (bedroom): 0.180 vs hand-set 0.244 — learned more accurate on held-out night hours")


def test_learned_prior_line_names_both_gates_even_when_aggregate_adopts(tmp_path):
    site, _ = _priors_site(tmp_path, largest=5, days=5, adopted=True, aggregate=30)
    line = mt.learned_prior_line(site, NOW)
    assert line == ("learned night prior (bedroom): adopted; best 5h/20 5d/20, night 30h/5d "
                    "(need 20d) — hand-set only")


def test_learned_prior_line_reports_the_live_shape(tmp_path):
    site, _ = _priors_site(tmp_path)
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): not adopted; best 5h/20 5d/20, night 7h/5d "
        "(need 20d) — hand-set only")


def test_learned_prior_line_says_when_a_cell_can_clear_both_gates(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=30)
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): adopted; best 25h/20 25d/20, night 30h/25d "
        "(days met) — 1h usable, rest hand-set")
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"]["23"]["beats_hand_set"] = False
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW).endswith("— hand-set only")


def test_learned_prior_line_does_not_count_a_hour_below_the_hand_set_prior(tmp_path):
    """A cleared hour below the fallback never drives a night guess.

    Live shape (2026-12-11): the bedroom's only gate-clearing night hour is
    23Z with p_active 0.15, while the living room falls back to 0.4 at that
    hour. map_render.add_guesses takes the max over both rooms, so the guess
    keeps 0.4 and the learned 0.15 is never used; "1h usable" would promise a
    learned prior the renderer does not consume.
    """
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=True, aggregate=109)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"]["23"]["p_active"] = 0.15
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert line.endswith("— 1h clear the hour gates but none beats the hand-set prior: none in use")
    assert "usable" not in line
    doc["rooms"]["bedroom"]["by_hour_utc"]["23"]["p_active"] = 0.41
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW).endswith("— 1h usable, rest hand-set")


def test_learned_prior_line_marks_a_level_only_aggregate(tmp_path):
    """A usable hour in a gate that loses to the night base rate is not a rhythm.

    The aggregate can adopt (it beats the hand-set constant) while its Brier is
    no better than one night rate for every hour. The hour then adds nothing
    over the level, and "1h usable" alone would read as a learned hour shape.
    The base rate is not a second adoption gate, so the count stays.
    """
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(
        brier_learned=0.2130, brier_hand_set=0.2161, brier_night_base=0.2038)
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW).endswith("— 1h usable (level-only), rest hand-set")
    doc["rooms"]["bedroom"]["night_gate"]["brier_learned"] = 0.1900
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW).endswith("— 1h usable, rest hand-set")


def test_learned_prior_line_needs_a_numeric_base_rate_to_mark_level_only(tmp_path):
    """Without a scored base rate the line keeps the older wording: shape unscored."""
    site, _ = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    assert mt.learned_prior_line(site, NOW).endswith("— 1h usable, rest hand-set")


def test_learned_prior_line_names_an_unconfirmed_clustered_margin(tmp_path):
    """An "adopted" verdict rests on a pooled margin; say when day clustering undercuts it.

    Live 2026-12-18: the bedroom night gate was adopted (Brier 0.1905 vs hand-set
    0.2198) while the paired per-date margin was t -1.16 (se 0.0153), not
    significant. The count line read "adopted ... none in use" with no hint that
    the adoption itself is unconfirmed. The clause names the night window and the
    margin's side; a gate without clustered evidence keeps the older wording.
    """
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=97)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(
        clustered_mean=-0.0177, clustered_se=0.0153, clustered_t=-1.16,
        clustered_significant=False)
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert "not significant once night hours are clustered by date (t -1.16, learned side)" in line
    assert line.endswith("— 1h usable, rest hand-set")
    doc["rooms"]["bedroom"]["night_gate"].pop("clustered_significant")
    path.write_text(json.dumps(doc))
    assert "clustered" not in mt.learned_prior_line(site, NOW)


def test_learned_prior_line_pairs_largest_hour_count_with_its_day_count(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=5, adopted=True, aggregate=30)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"] = {
        "23": {"heldout_n": 25, "heldout_days": 5, "p_active": 0.9, "beats_hand_set": True},
        "22": {"heldout_n": 5, "heldout_days": 25, "p_active": 0.9, "beats_hand_set": True},
    }
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): adopted; best 25h/20 5d/20, night 30h/5d "
        "(need 20d) — hand-set only")


def test_learned_prior_line_counts_only_cells_clearing_gates_and_brier(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=False, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"] = {
        "21": {"heldout_n": 25, "heldout_days": 25, "p_active": 0.9, "beats_hand_set": True},
        "22": {"heldout_n": 30, "heldout_days": 30, "p_active": 0.9, "beats_hand_set": False},
        "23": {"heldout_n": 40, "heldout_days": 10, "p_active": 0.9, "beats_hand_set": True},
        "0": {"heldout_n": 35, "heldout_days": 35, "p_active": 0.9, "beats_hand_set": True},
    }
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): not adopted; best 40h/20 10d/20, night 80h/25d "
        "(days met, Brier not beaten) — 2h clear the hour gates, but the aggregate is not adopted: none in use")
    doc["rooms"]["bedroom"]["night_gate"]["adopted"] = True
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): adopted; best 40h/20 10d/20, night 80h/25d "
        "(days met) — 2h usable, rest hand-set")

def test_learned_prior_line_counts_only_cells_the_renderer_can_score(tmp_path):
    """A cell without a numeric p_active is not one the renderer consumes.

    map_render.room_prior returns a learned value only for a cell that also
    carries a numeric p_active, so a cell clearing the count and accuracy gates
    without one still keeps the hand-set prior. The line must not credit it, or
    "Nh usable" promises night guesses the renderer never makes.
    """
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"]["21"] = {
        "heldout_n": 25, "heldout_days": 25, "beats_hand_set": True}
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert "1h usable" in line


def test_learned_prior_line_counts_only_hours_the_renderer_scores_at_night(tmp_path):
    """A bedroom cell outside the night window is never asked for by the renderer.

    map_render.add_guesses asks room_prior("bedroom", h) only when h is in
    21-05Z; a daytime hour uses the living-room prior instead. A daytime
    bedroom cell that clears every gate must not be credited as a usable
    night hour, and must not supply the "best" clause either.
    """
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=True, aggregate=81)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"] = {
        "12": {"heldout_n": 25, "heldout_days": 25, "p_active": 0.64, "beats_hand_set": True},
        "23": {"heldout_n": 20, "heldout_days": 20, "p_active": 0.9, "beats_hand_set": True},
    }
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom): adopted; best 20h/20 20d/20, night 81h/20d "
        "(days met) — 1h usable, rest hand-set")


def test_learned_prior_line_does_not_read_gate_clearing_hours_as_in_use(tmp_path):
    """A night gate that loses on the aggregate keeps the hand-set prior everywhere.

    Live shape (2026-12-08): the bedroom hours 11 and 19 clear both count gates
    and their own Brier, while the aggregate night gate is not adopted (0.268 vs
    0.232). Counted as "usable", those hours read as learned priors in use,
    contradicting the same line's "hand-set only" verdict and the renderer, which
    keeps the hand-set prior for every hour of a non-adopted gate.
    """
    site, _ = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=81)
    line = mt.learned_prior_line(site, NOW)
    assert "1h clear the hour gates, but the aggregate is not adopted: none in use" in line
    assert "usable" not in line


def test_learned_prior_line_does_not_call_an_unknown_gate_not_adopted(tmp_path):
    """A gate with no adoption verdict is UNKNOWN, not a losing decision.

    ``learned_prior_line`` names the state ``adoption UNKNOWN`` when
    ``night_gate.adopted`` is absent, and the verdict clause must not then
    assert the aggregate "is not adopted": that states a verdict the artifact
    never gave, the same error the line avoids elsewhere by printing UNKNOWN.
    The renderer consumes a learned hour only when adopted is True
    (``map_render.room_prior``), so "none in use" still holds.
    """
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=81)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].pop("adopted")
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert "adoption UNKNOWN" in line
    assert "adoption is UNKNOWN: none in use" in line
    assert "is not adopted" not in line


def test_learned_prior_line_shows_the_aggregate_shortfall_behind_a_passing_cell(tmp_path):
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=63)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"]["heldout_days"] = 19
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_line(site, NOW)
    assert line == ("learned night prior (bedroom): not adopted; best 20h/20 20d/20, night 63h/19d "
                    "(need 20d) — 1h clear the hour gates, but the aggregate is not adopted: none in use")



def test_learned_prior_line_fails_closed_on_a_malformed_night_cell(tmp_path):
    """A malformed night cell is not silently dropped while the line reads cases.

    The docstring promises malformed evidence stays UNKNOWN. Skipping a cell
    whose held-out counts are not numbers let the line print the remaining
    well-formed hours as if the artifact were sound, which is the one reading
    a reader cannot distinguish from a clean artifact.
    """
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=True, aggregate=81)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"]["22"] = {
        "heldout_n": "bogus", "heldout_days": 20, "p_active": 0.9, "beats_hand_set": True}
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_line(site, NOW) == (
        "learned night prior (bedroom) UNKNOWN (malformed night hour cell)")


def test_learned_brier_line_names_the_accuracy_gate_behind_the_day_gate(tmp_path):
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=64)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.2866, brier_hand_set=0.2444)
    path.write_text(json.dumps(doc))
    assert "(days met, Brier not beaten)" in mt.learned_prior_line(site, NOW)
    line = mt.learned_prior_brier_line(site, NOW)
    assert line == "learned Brier (bedroom): 0.287 vs hand-set 0.244 — learned less accurate, hand-set kept"


def test_learned_prior_line_names_unavailable_camera_nights_when_days_are_met(tmp_path):
    """A met day count can hide a mostly unobserved night and must say so.

    Live shape (2026-12-11): 29 night dates and 109 held-out hours met the day
    gate while the bedroom camera was unreachable most nights (164 of 276 night
    hours all-unavailable). "days met, Brier not beaten" alone reads as a fit
    problem, so the same clause names the share of night hours with no frame.
    """
    site, path = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=64)
    doc = json.loads(path.read_text())
    doc["room_hours"]["bedroom"].update(night=276, night_unavailable=164)
    path.write_text(json.dumps(doc))
    assert "(days met, Brier not beaten, 59% of camera-night hours with no usable frame)" in (
        mt.learned_prior_line(site, NOW))


def test_learned_prior_line_stays_silent_without_night_supply_counts(tmp_path):
    """An artifact without the night counts cannot be turned into a supply claim."""
    site, _ = _priors_site(tmp_path, largest=20, days=20, adopted=False, aggregate=64)
    line = mt.learned_prior_line(site, NOW)
    assert "days met, Brier not beaten)" in line
    assert "unavailable" not in line


def test_learned_brier_line_says_when_learned_beats_hand_set(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.18, brier_hand_set=0.2444)
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_brier_line(site, NOW) == (
        "learned Brier (bedroom): 0.180 vs hand-set 0.244 — learned more accurate on held-out night hours")


def test_learned_brier_line_does_not_call_equal_scores_less_accurate(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.2444, brier_hand_set=0.2444)
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_brier_line(site, NOW)
    assert "less accurate" not in line and "more accurate" not in line
    assert line == "learned Brier (bedroom): 0.244 vs hand-set 0.244 — equal on held-out night hours, hand-set kept"


def test_learned_brier_line_says_a_level_win_is_not_an_hour_shape(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(
        brier_learned=0.20, brier_hand_set=0.2444, brier_night_base=0.20)
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_brier_line(site, NOW)
    assert line == ("learned Brier (bedroom): 0.200 vs hand-set 0.244, night base 0.200 — "
                    "beats the constant but not the base rate: level, not hour shape")


def test_learned_brier_line_names_a_shape_win_over_the_base_rate(tmp_path):
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=True, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(
        brier_learned=0.18, brier_hand_set=0.2444, brier_night_base=0.22)
    path.write_text(json.dumps(doc))
    line = mt.learned_prior_brier_line(site, NOW)
    assert line == ("learned Brier (bedroom): 0.180 vs hand-set 0.244, night base 0.220 — "
                    "beats both on held-out night hours")


def test_learned_brier_line_prints_the_base_rate_when_learned_loses(tmp_path):
    """A refusal must still say which of the three scores is best.

    Live 2026-12-12: learned 0.227, hand-set 0.222, base 0.216. The line named
    only the first two, so a reader could not tell that the no-hour rate was
    the best of the three -- the constant was kept, but not because it was the
    strongest evidence.
    """
    site, path = _priors_site(tmp_path, largest=25, days=25, adopted=False, aggregate=80)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(
        brier_learned=0.2268, brier_hand_set=0.2215, brier_night_base=0.2163)
    path.write_text(json.dumps(doc))
    assert mt.learned_prior_brier_line(site, NOW) == (
        "learned Brier (bedroom): 0.227 vs hand-set 0.222, night base 0.216 — "
        "learned less accurate, hand-set kept")


def test_learned_brier_line_fails_closed_on_missing_or_non_numeric_scores(tmp_path):
    site, path = _priors_site(tmp_path)
    assert "UNKNOWN" in mt.learned_prior_brier_line(site, NOW)  # fixture has no scores
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned="0.1", brier_hand_set=0.2444)
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_brier_line(site, NOW)
    path.unlink()
    assert "UNKNOWN" in mt.learned_prior_brier_line(site, NOW)


def test_model_from_site_draws_learned_brier_line(tmp_path):
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.2866, brier_hand_set=0.2444)
    path.write_text(json.dumps(doc))
    model = mt.model_from_site(site, NOW)
    assert any(s.startswith("learned Brier (bedroom): 0.287") for s in model["status"])
    assert "learned Brier (bedroom): 0.287" in mt.frame(model, NOW, color=False)

def test_learned_prior_line_fails_closed_on_missing_night_day_count(tmp_path):
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].pop("heldout_days")
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)

def test_learned_prior_line_fails_closed(tmp_path):
    site, path = _priors_site(tmp_path)
    path.unlink()
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)
    path.write_text("not json")
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)


def test_learned_lines_name_both_rooms_a_reader_could_confuse(tmp_path):
    """Bedroom hand-set only while living room learns must not read as a contradiction.

    Live shape (2026-12-02): the bedroom gate is not adopted, so the count and
    Brier lines report hand-set, while the renderer's person guesses outside
    21-05Z consume adopted living-room hour priors. Both sentences then appear in
    one pane with no room named, and "hand-set only" beside "learned living-room
    hour prior" tells a reader nothing is learned anywhere.
    """
    site, path = _priors_site(tmp_path, largest=20, days=19, adopted=False, aggregate=67)
    doc = json.loads(path.read_text())
    doc["rooms"]["bedroom"]["night_gate"].update(brier_learned=0.2755, brier_hand_set=0.24)
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {
            # hours the renderer actually consumes: within every gate, by day and at night
            "10": {"heldout_n": 22, "heldout_days": 22, "p_active": 0.73, "beats_hand_set": True},
            "13": {"heldout_n": 25, "heldout_days": 25, "p_active": 0.56, "beats_hand_set": True},
            "17": {"heldout_n": 20, "heldout_days": 20, "p_active": 0.61, "beats_hand_set": True},
            # consumed in the night window too, where it competes with the bedroom prior
            "23": {"heldout_n": 26, "heldout_days": 26, "p_active": 0.46, "beats_hand_set": True},
            # consumes nothing: fails the accuracy gate despite ample evidence
            "12": {"heldout_n": 26, "heldout_days": 26, "p_active": 0.9, "beats_hand_set": False},
        },
        "night_gate": {"adopted": True, "heldout_n": 196, "heldout_days": 27},
        "day_gate": {"adopted": True, "heldout_n": 410, "heldout_days": 37}}
    path.write_text(json.dumps(doc))

    bed = mt.learned_prior_line(site, NOW)
    brier = mt.learned_prior_brier_line(site, NOW)
    day = mt.learned_day_prior_line(site, NOW)
    # Each line names the room it scores; the two rooms never share a label.
    assert "(bedroom)" in bed and "(bedroom)" in brier
    assert "living room" in day and "living room" not in bed and "bedroom" not in day
    # The bedroom verdict is unchanged; only its scope became explicit.
    assert bed.startswith("learned night prior (bedroom): not adopted;")
    assert bed.endswith("— hand-set only")
    # The day line states the verdict and counts only the hours the renderer uses.
    assert "adopted; 4 hours usable" in day
    assert "21-05Z" in day and "410h/37d" in day
    # No pane-wide contradiction remains: both rooms' verdicts are visible.
    assert all("UNKNOWN" not in s for s in (bed, brier, day))



def test_learned_day_prior_line_counts_only_cells_the_renderer_can_score(tmp_path):
    """A cell without a numeric p_active is not one the renderer consumes.

    map_render.room_prior needs p_active to return a learned value: a cell that
    clears the count and accuracy gates but carries no p_active still keeps the
    hand-set prior. The line must not credit it, or "N daytime hours usable"
    promises guesses the renderer never makes.
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {
            "12": {"heldout_n": 30, "heldout_days": 30, "beats_hand_set": True, "p_active": 0.9},
            "13": {"heldout_n": 30, "heldout_days": 30, "beats_hand_set": True},
        },
        "night_gate": {"adopted": True, "heldout_n": 200, "heldout_days": 30},
        "day_gate": {"adopted": True, "heldout_n": 500, "heldout_days": 36}}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert "adopted; 1 hours usable, 1 drive a guess" in line


def test_learned_day_prior_line_separates_hours_that_can_drive_a_night_guess(tmp_path):
    """A night hour below the bedroom's hand-set prior loses the max and drives nothing.

    map_render.add_guesses keeps a prior only when it beats the last label's
    confidence. Outside the night window the living room is the only candidate,
    so every usable hour there can drive a guess; inside it the value is the max
    over both rooms and the bedroom falls back to 0.4 for every thumbed-out
    night hour, so a learned 0.15 at 02Z never wins. Counting it as driving
    would promise a night guess the renderer does not make.
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {
            "10": {"heldout_n": 30, "heldout_days": 30, "p_active": 0.7, "beats_hand_set": True},
            "22": {"heldout_n": 30, "heldout_days": 30, "p_active": 0.6, "beats_hand_set": True},
            "2": {"heldout_n": 30, "heldout_days": 30, "p_active": 0.15, "beats_hand_set": True},
            "4": {"heldout_n": 30, "heldout_days": 30, "p_active": 0.4, "beats_hand_set": True},
        },
        "night_gate": {"adopted": True, "heldout_n": 200, "heldout_days": 30},
        "day_gate": {"adopted": True, "heldout_n": 500, "heldout_days": 36}}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    # 4 hours clear the gates; at night only 22Z beats 0.4 (04Z equals it, not above).
    assert "adopted; 4 hours usable, 2 drive a guess" in line


def test_learned_day_prior_line_says_when_the_margin_is_unconfirmed(tmp_path):
    """A pooled Brier margin that does not survive day clustering is not a shape proof.

    The living room's night gate is adopted on the pooled score, but the line
    names the prior consumed by *day*: its margin is scored on daytime hours
    against the day base rate (live 2026-12-12: day t -1.23), never the night
    gate's t. The line still reports the adoption; it must say the day margin
    is unconfirmed, and stay silent when the day block carries no clustered
    evidence (older artifacts never scored it).
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    gate = {"adopted": True, "heldout_n": 200, "heldout_days": 30,
            "clustered_mean": -0.0127, "clustered_t": -1.26, "clustered_significant": False}
    day_gate = {"adopted": True, "heldout_n": 500, "heldout_days": 36,
                "clustered_mean": -0.0074, "clustered_t": -1.23, "clustered_significant": False}
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {"12": {"heldout_n": 30, "heldout_days": 30,
                               "beats_hand_set": True, "p_active": 0.9}},
        "night_gate": gate, "day_gate": day_gate}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert "adopted; 1 hours usable" in line
    assert line.endswith("not significant once day hours are clustered by date "
                         "(t -1.23, learned side)")
    assert "-1.26" not in line
    day_gate.pop("clustered_significant")
    path.write_text(json.dumps(doc))
    assert "clustered" not in mt.learned_day_prior_line(site, NOW)



def test_learned_day_prior_line_names_unconfirmed_night_margin_when_it_drives(tmp_path):
    """A driving living-room night hour carries its own clustered caveat.

    Live 2026-12-14: living-room day adopted (t -0.87) and night adopted
    (t -1.62), with 2 night hours driving a guess. The line named only the
    day t, so a reader could take the night prior as confirmed. When no
    night hour beats 0.4, the night gate drives nothing and its t stays out,
    as the margin-unconfirmed test above already pins for a day-only shape.
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {
            "12": {"heldout_n": 30, "heldout_days": 30, "beats_hand_set": True, "p_active": 0.9},
            "22": {"heldout_n": 30, "heldout_days": 30, "beats_hand_set": True, "p_active": 0.6},
            "2": {"heldout_n": 30, "heldout_days": 30, "beats_hand_set": True, "p_active": 0.15},
        },
        "night_gate": {"adopted": True, "heldout_n": 200, "heldout_days": 30,
                       "clustered_t": -1.62, "clustered_significant": False},
        "day_gate": {"adopted": True, "heldout_n": 500, "heldout_days": 36,
                     "clustered_t": -0.87, "clustered_significant": False}}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert "once day hours are clustered by date (t -0.87, learned side)" in line
    assert line.endswith("once night hours are clustered by date (t -1.62, learned side)")
    # Live 2026-12-16: day base-side beside night learned-side read as a
    # contradiction when both clauses opened ", but the margin...". The
    # second clause joins with "; and", so "but" appears once.
    assert line.count("but the margin") == 1
    assert "; and the margin is not significant once night hours" in line
    # No night hour above 0.4: the night gate drives nothing, so its t goes.
    doc["rooms"]["living_room"]["by_hour_utc"]["22"]["p_active"] = 0.3
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert "-1.62" not in line and "(t -0.87, learned side)" in line


def test_clustered_clause_names_which_side_the_margin_favours():
    """The t's sign decides the wording: a positive t is a loss, not a weak win.

    Live 2026-12-15: the living-room day gate printed "(t 0.51)" -- the learned
    prior was worse than the day base once dates were the unit -- beside
    "adopted", reading as an unconfirmed win. The bedroom night gate printed
    "(t -1.11)". The clause keeps the number and names the side.
    """
    losing = {"clustered_t": 0.51, "clustered_significant": False}
    winning = {"clustered_t": -1.11, "clustered_significant": False}
    assert mt._clustered_clause(losing, "day").endswith("(t 0.51, base side)")
    assert mt._clustered_clause(winning).endswith("(t -1.11, learned side)")
    assert mt._clustered_clause({"clustered_significant": False}) == (
        ", but the margin is not significant once night hours are clustered by date"
        " (no t recorded)")
    # A significant margin or a gate without the field says nothing at all.
    assert mt._clustered_clause({"clustered_t": -3.0, "clustered_significant": True}) == ""
    assert mt._clustered_clause({"clustered_t": -3.0}) == ""


def test_learned_day_prior_line_fails_closed(tmp_path):
    """A gate that is not adopted, or missing counts, never credits a learned guess."""
    site, path = _priors_site(tmp_path)
    assert "not adopted" in mt.learned_day_prior_line(site, NOW)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {"by_hour_utc": {},
                                  "night_gate": {"adopted": True},
                                  "day_gate": {"adopted": True}}
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_day_prior_line(site, NOW)
    # Legacy shape (2026-12-13): an adopted night gate with no day gate at all
    # must not license day hours — the renderer fails closed to hand-set by
    # day, and this line must say so instead of crediting the night verdict.
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {"12": {"heldout_n": 30, "heldout_days": 30,
                               "beats_hand_set": True, "p_active": 0.9}},
        "night_gate": {"adopted": True, "heldout_n": 200, "heldout_days": 30}}
    path.write_text(json.dumps(doc))
    assert "not adopted" in mt.learned_day_prior_line(site, NOW)
    path.write_text("[]")
    assert "not an object" in mt.learned_prior_line(site, NOW)
    doc = json.loads((_priors_site(tmp_path)[1]).read_text())
    doc.pop("generated_utc")

    path.write_text(json.dumps(doc))
    assert "undated" in mt.learned_prior_line(site, NOW)
    doc["generated_utc"] = "2026-11-13T23:00:00"
    path.write_text(json.dumps(doc))
    assert "time UNKNOWN" in mt.learned_prior_line(site, NOW)
    doc["generated_utc"] = "yesterday"
    path.write_text(json.dumps(doc))
    assert "time malformed" in mt.learned_prior_line(site, NOW)
    doc["generated_utc"] = "2026-11-11T23:00:00+00:00"
    path.write_text(json.dumps(doc))
    assert "outside the 48h gate" in mt.learned_prior_line(site, NOW)
    doc["generated_utc"] = "2026-11-14T00:00:00+00:00"
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)


def test_learned_day_prior_line_keeps_the_other_rooms_adopted_day_gate(tmp_path):
    """A refused living-room day gate is not "hand-set only".

    By day the guess is the max over both rooms (map_render._best_hour_prior),
    and the bedroom's day gate is adopted: live 2026-12-19 11Z the bedroom hour
    prior 0.88 drove the guess while this line read "guesses use hand-set 0.4".
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {},
        "night_gate": {"adopted": True},
        "day_gate": {"adopted": False}}
    doc["rooms"]["bedroom"]["day_gate"] = {"adopted": True, "heldout_n": 422,
                                           "heldout_days": 43}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert line.startswith("learned day prior (living room): not adopted;")
    assert "bedroom day gate adopted (held-out 422h/43d)" in line, line
    assert "hand-set 0.4 is the floor" in line, line
    # Neither room adopted by day: the constant really is all that is left.
    doc["rooms"]["bedroom"]["day_gate"]["adopted"] = False
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert line.endswith("not adopted — day prior falls back to hand-set 0.4"), line
    # Adopted gate with missing counts: the clause says UNKNOWN, never a number.
    doc["rooms"]["bedroom"]["day_gate"] = {"adopted": True}
    path.write_text(json.dumps(doc))
    assert "held-out counts UNKNOWN" in mt.learned_day_prior_line(site, NOW)


def test_learned_day_prior_line_names_the_level_not_the_constant_as_the_floor(tmp_path):
    """A refused day gate with a measured level does not fall back to 0.4.

    Live 2026-12-22: the living-room day gate was refused (clustered t 0.48,
    base side) but its level 0.526 beat the hand-set 0.4, and map_render
    returned that level for every day hour 05-08Z, 16Z, 18-20Z. The line said
    "hand-set 0.4 is the floor", which a reader would take as the day prior
    being the constant.
    """
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    doc["rooms"]["living_room"] = {
        "by_hour_utc": {},
        "night_gate": {"adopted": False},
        "day_gate": {"adopted": False,
                     "reason": "clustered t 0.48, base side",
                     "level": {"p_level": 0.526, "brier_level": 0.2457,
                               "brier_hand_set": 0.2654, "heldout_n": 670,
                               "heldout_days": 46}}}
    doc["rooms"]["bedroom"]["day_gate"] = {"adopted": False}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert line.endswith("not adopted — day prior falls back to room level 0.53"), line
    # A level refused by its newest-days forward slice is not the floor: the
    # renderer keeps the hand-set 0.4 for those hours, so the line says so too.
    doc["rooms"]["living_room"]["day_gate"]["level"]["forward_confirmed"] = False
    path.write_text(json.dumps(doc))
    assert mt.learned_day_prior_line(site, NOW).endswith(
        "not adopted — day prior falls back to hand-set 0.4")
    doc["rooms"]["living_room"]["day_gate"]["level"].pop("forward_confirmed")
    path.write_text(json.dumps(doc))
    # The other room's adopted gate still wins the clause, but names the level floor.
    doc["rooms"]["bedroom"]["day_gate"] = {"adopted": True, "heldout_n": 456,
                                           "heldout_days": 45}
    path.write_text(json.dumps(doc))
    line = mt.learned_day_prior_line(site, NOW)
    assert "bedroom day gate adopted (held-out 456h/45d)" in line, line
    assert "room level 0.53 is the floor" in line, line
    # A non-numeric level is not a level: the constant stays.
    doc["rooms"]["living_room"]["day_gate"]["level"] = {"p_level": "0.526"}
    path.write_text(json.dumps(doc))
    assert "hand-set 0.4 is the floor" in mt.learned_day_prior_line(site, NOW)
    # A refused gate with no reason is not applied by map_render.room_prior:
    # it falls through to the hand-set constant, so the floor line must too.
    doc["rooms"]["living_room"]["day_gate"] = {
        "adopted": False,
        "level": {"p_level": 0.526, "brier_level": 0.2457,
                  "brier_hand_set": 0.2654, "heldout_n": 670,
                  "heldout_days": 46}}
    doc["rooms"]["bedroom"]["day_gate"] = {"adopted": False}
    path.write_text(json.dumps(doc))
    assert mt.learned_day_prior_line(site, NOW).endswith(
        "not adopted — day prior falls back to hand-set 0.4")


def test_learned_prior_line_rejects_legacy_validation_and_missing_day_counts(tmp_path):
    site, path = _priors_site(tmp_path)
    doc = json.loads(path.read_text())
    del doc["validation"]
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)

    doc["validation"] = "leave-one-day-out"
    del doc["rooms"]["bedroom"]["by_hour_utc"]["23"]["heldout_days"]
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)

    doc["v"] = 1
    del doc["validation"]
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)

    doc = json.loads((_priors_site(tmp_path)[1]).read_text())
    doc["rooms"]["bedroom"]["by_hour_utc"]["23"]["heldout_n"] = "many"
    path.write_text(json.dumps(doc))
    assert "UNKNOWN" in mt.learned_prior_line(site, NOW)


def test_model_from_site_draws_learned_prior_gate_line(tmp_path):
    site, _ = _priors_site(tmp_path)
    model = mt.model_from_site(site, NOW)
    assert any(s.startswith("learned night prior (bedroom):") for s in model["status"])
    # Status lines wrap to MAX_WIDTH - 4 with a continuation indent; a long line
    # must carry its verdict across the wrap, never lose it to truncation.
    text = mt.frame(model, NOW, color=False)
    gate = next(s for s in model["status"] if s.startswith("learned night prior (bedroom):"))
    assert all(w in text for w in gate.split())
    assert all(len(line) <= mt.MAX_WIDTH for line in text.splitlines())


def _bias_slots(hour, count):
    """Unique past timestamps in one UTC hour, spreading across days (4 per day)."""
    return [datetime.datetime(2026, 11, 13 - i // 4, hour, (i % 4) * 15, tzinfo=UTC)
            for i in range(count)]


def _bias_activity(bed_win_hours, living_win_hours):
    """Shared 15-min buckets; each (hour, count) names the room that wins there."""
    bed, liv = [], []
    for room, wins in (("bed", bed_win_hours), ("liv", living_win_hours)):
        for hour, count in wins:
            for when in _bias_slots(hour, count):
                iso = when.isoformat(timespec="seconds")
                bed.append({"utc_iso": iso, "activity": 0.09 if room == "bed" else 0.03})
                liv.append({"utc_iso": iso, "activity": 0.03 if room == "bed" else 0.09})
    return {"generated_utc": "2026-11-13T23:49:00Z",
            "rooms": {"bedroom": {"buckets": bed}, "living room": {"buckets": liv}}}


def _bias_site(tmp_path, activity):
    hh = tmp_path / "site" / "spatial" / "work" / "household"
    hh.mkdir(parents=True, exist_ok=True)
    (hh / "activity.json").write_text(json.dumps(activity))
    return str(tmp_path / "site")


def test_camera_bias_reports_near_constant_bedroom(tmp_path):
    site = _bias_site(tmp_path, _bias_activity([(10, 20), (11, 10)], []))
    line = mt.camera_room_bias_line(site, NOW)
    assert "bedroom busier in 100% of 30 shared buckets" in line
    assert "(newest 12 h old)" in line
    assert "it leads in all 2 measured hours" in line
    assert "near-constant, not a person signal" in line


def test_camera_bias_counts_only_measured_hours(tmp_path):
    # hour 12 has 2 buckets (< CAMERA_BIAS_MIN_HOUR_N) and leans living room: not measured, no flip
    site = _bias_site(tmp_path, _bias_activity([(10, 20), (11, 10)], [(12, 2)]))
    line = mt.camera_room_bias_line(site, NOW)
    assert "it leads in all 2 measured hours" in line
    assert "occupied" not in line


def test_camera_bias_unknown_when_no_hour_is_measured(tmp_path):
    site = _bias_site(tmp_path, _bias_activity([(10, 2)], [(11, 2)]))
    line = mt.camera_room_bias_line(site, NOW)
    assert "UNKNOWN" in line

def test_camera_bias_ignores_dim_buckets(tmp_path):
    # The busier-room comparison must not be won or lost by a floor reading:
    # dim buckets (mean_luma under DIM_LUMA) drop out of the shared series, as
    # _dim_bucket already drops them from the quietest-hour lines.
    activity = _bias_activity([(10, 20)], [])
    for b in activity["rooms"]["bedroom"]["buckets"]:
        b["mean_luma"] = 5.0
    line = mt.camera_room_bias_line(_bias_site(tmp_path, activity), NOW)
    assert "UNKNOWN" in line and "only 0 shared" in line, line


def test_camera_bias_names_the_flip_hour(tmp_path):
    site = _bias_site(tmp_path, _bias_activity([(10, 20)], [(11, 10)]))
    line = mt.camera_room_bias_line(site, NOW)
    assert "bedroom busier in 66% of 30 shared buckets" in line
    assert "living room leads at 11Z" in line


def test_camera_bias_fails_closed(tmp_path):
    assert "UNKNOWN" in mt.camera_room_bias_line(str(tmp_path / "absent"), NOW)
    thin = _bias_activity([(10, 3)], [])
    assert "only 3 shared activity buckets" in mt.camera_room_bias_line(_bias_site(tmp_path, thin), NOW)


def _supply_site(tmp_path, hours, bedroom=(10, 4), living=(10, 0), bedroom_night=None,
                 living_night=None):
    """A feature store with `hours` rows before NOW; each camera tuple is (attempts, unavailable).

    ``*_night`` overrides the tuple for hours 22-09Z, so a test can give the two bands
    different delivery; without it both bands use the same tuple."""
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    start = int(NOW.timestamp()) - 3600 * hours
    rows = []
    for k in range(hours):
        t = start + 3600 * k
        hour = time.gmtime(t).tm_hour
        night = hour >= 22 or hour < 9
        bed = bedroom_night if (night and bedroom_night) else bedroom
        liv = living_night if (night and living_night) else living
        cam = {"bedroom": {"n": bed[0], "unavailable": bed[1], "blind": 0},
               "living room": {"n": liv[0], "unavailable": liv[1], "blind": 0}}
        rows.append(json.dumps({"t": t, "hour": "x", "camera": cam}))
    path.write_text("\n".join(rows) + "\n")
    return str(tmp_path / "site")


def test_camera_supply_names_a_standing_bedroom_gap(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 8), living=(10, 0))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) captured 52 of 260 recorded attempts (20%)" in line
    assert "bedroom (night) captured 44 of 220 recorded attempts (20%)" in line
    assert "standing gap, not one failed attempt" in line
    assert "living room (day) 100%" in line
    assert "48 hours read" in line


def test_camera_supply_names_missing_hourly_camera_records(tmp_path):
    site = _supply_site(tmp_path, 168)
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    # Nine whole hours have no hourly camera record for either room.
    path.write_text("\n".join(json.dumps(row) for row in rows[:70] + rows[79:]) + "\n")

    line = mt.camera_supply_line(site, NOW)

    assert "9 hours have no hourly store row (159/168 hours read)" in line


def test_recent_camera_supply_uses_singular_for_one_missing_hour(tmp_path):
    site = _supply_site(tmp_path, 48)
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    cutoff = NOW.timestamp() - mt.CAMERA_SUPPLY_RECENT_WINDOW_S
    kept = [row for row in rows if row["t"] >= cutoff]
    one_missing = [row for row in rows if row not in kept] + kept[1:]
    path.write_text("\n".join(json.dumps(row) for row in one_missing) + "\n")

    line = mt.camera_supply_recent_line(site, NOW)

    assert "1 hour has no hourly store row (23/24 hours read)" in line


def test_camera_supply_quiet_when_every_room_delivers(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 0), living=(10, 0))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) 100%, bedroom (night) 100%" in line
    assert "living room (day) 100%, living room (night) 100%" in line
    assert "of recorded capture attempts" in line
    assert "standing gap" not in line


def test_camera_supply_half_is_not_yet_a_gap(tmp_path):
    # exactly half delivered is the threshold itself, named only below it
    site = _supply_site(tmp_path, 48, bedroom=(10, 5), living=(10, 0))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) 50%" in line
    assert "bedroom (night) 50%" in line
    assert "standing gap" not in line


def test_camera_supply_explains_losses_above_the_gap_threshold(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 3), living=(10, 0))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) 70% (78 unavailable)" in line
    assert "bedroom (night) 70% (66 unavailable)" in line
    assert "standing gap" not in line

def test_camera_supply_summary_joins_mixed_loss_reasons(tmp_path):
    # Above the threshold the summary still names losses; both kinds read as one joined
    # parenthetical, the same form a named gap's mixture uses.
    site = _supply_site(tmp_path, 48, bedroom=(10, 3), living=(10, 0))
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    for row in rows:
        row["camera"]["bedroom"]["blind"] = 1
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_supply_line(site, NOW)
    assert "(78 unavailable + 26 blind)" in line
    assert "standing gap" not in line


def test_camera_supply_keeps_blind_frames_apart_from_unreachable_ones(tmp_path):
    # Same 20% delivery, different cause: a blind lens is a local aim/cover problem, an
    # unavailable frame is the camera or its host not answering. The gap must say which.
    site = _supply_site(tmp_path, 48, bedroom=(10, 8), living=(10, 0))
    line = mt.camera_supply_line(site, NOW)
    assert "all 208 lost frames unavailable" in line
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    for row in rows:
        cam = row["camera"]["bedroom"]
        cam["blind"], cam["unavailable"] = cam["unavailable"], 0
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_supply_line(site, NOW)
    assert "all 208 lost frames blind" in line
    assert "unavailable" not in line
    day_row = next(row for row in rows
                   if not (time.gmtime(row["t"]).tm_hour >= 22 or time.gmtime(row["t"]).tm_hour < 9))
    day_row["camera"]["bedroom"].update(blind=1, unavailable=7)
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_supply_line(site, NOW)
    assert "lost 7 unavailable + 201 blind" in line

def test_camera_supply_counts_dark_flat_ok_frames_as_lost_not_captured(tmp_path):
    # A dark_flat ok frame is status ok but carries no usable image; the
    # producer counts it under "dark_flat". Counting it as captured reported
    # delivery the lens did not make: live 2026-12-12 21Z bedroom had 9
    # dark_flat + 4 unavailable of 13 and the supply count read 9 captured.
    site = _supply_site(tmp_path, 48, bedroom=(10, 0), living=(10, 0))
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    for row in rows:
        row["camera"]["bedroom"]["dark_flat"] = 8
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) captured 52 of 260 recorded attempts (20%)" in line
    assert "bedroom (night) captured 44 of 220 recorded attempts (20%)" in line
    assert "all 208 lost frames dark/flat" in line
    assert "unavailable" not in line and "blind" not in line.replace("dark/flat", "")

def test_camera_supply_reads_pre_dark_flat_key_rows_from_luma(tmp_path):
    # Rows written before the producer counted dark_flat carry no key, so the
    # explicit dark count reads 0 and every capture counted. Live 2026-12-12
    # 21Z bedroom: luma_max 0.96, no key — supply read the dark pairs captured.
    # A pre-key row at ordinary luma_max still counts captured.
    site = _supply_site(tmp_path, 48, bedroom=(10, 0), living=(10, 0))
    path = tmp_path / "site" / "features" / "house-hourly.jsonl"
    rows = [json.loads(raw) for raw in path.read_text().splitlines()]
    for row in rows:
        row["camera"]["bedroom"]["luma_max"] = 0.96
        row["camera"]["living room"]["luma_max"] = 16.0
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) captured 0 of 260 recorded attempts (0%)" in line
    assert "all 260 lost frames dark/flat" in line


def test_camera_supply_separates_a_night_only_gap(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 1), living=(10, 0),
                       bedroom_night=(10, 9))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) 90%" in line
    assert "bedroom (night) 10%" in line
    assert "(day) captured" not in line
    assert "(night) captured" in line


def test_supply_band_night_hours_are_the_printed_ones():
    # The line prints the band as night 22-09Z; the split must agree with it at both edges,
    # and it is deliberately not the map's night prior window (21-05Z).
    assert mt.CAMERA_SUPPLY_NIGHT == (22, 9)
    for hour, want in (("22", "night"), ("23", "night"), ("00", "night"), ("08", "night"),
                       ("09", "day"), ("12", "day"), ("21", "day")):
        assert mt._supply_band("2026-11-13T%s:00Z" % hour, None) == want
    assert mt.NIGHT_WINDOW != mt.CAMERA_SUPPLY_NIGHT

def test_camera_supply_names_a_short_day_band_beside_a_worse_night(tmp_path):
    # 70% day is above the 50% gap threshold, but most of its frames were still lost; it
    # must not read as healthy beside a 10% night band.
    site = _supply_site(tmp_path, 48, bedroom=(10, 3), living=(10, 0),
                       bedroom_night=(10, 9))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (night) captured" in line       # below the threshold: the standing gap
    # The band's raw counts are omitted: the gap text above already carries
    # them when the same band is below the shared threshold, and the repeat made
    # the line's last wrapped row a single word (live 2026-12-13 07:32Z).
    assert "day bands short of 75%: bedroom (day) 70%, all 78 lost frames unavailable" in line
    assert "bedroom (day) captured" not in line


def test_camera_supply_does_not_repeat_a_day_band_below_both_thresholds(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 8), living=(10, 0),
                       bedroom_night=(10, 9))
    line = mt.camera_supply_line(site, NOW)
    assert line.count("bedroom (day) captured") == 1
    assert "day bands short of" not in line


def test_camera_supply_does_not_name_a_healthy_day_band(tmp_path):
    # 80% day is above the day ceiling: nothing to add beside the night gap.
    site = _supply_site(tmp_path, 48, bedroom=(10, 2), living=(10, 0),
                       bedroom_night=(10, 9))
    line = mt.camera_supply_line(site, NOW)
    assert "bedroom (day) 80%" in line
    assert "day bands short of" not in line


def test_camera_supply_recent_line_shows_a_short_term_gap_separately(tmp_path):
    site = _supply_site(tmp_path, 48, bedroom=(10, 8), living=(10, 0))
    line = mt.camera_supply_recent_line(site, NOW)
    assert line.startswith("camera supply 24h (night 22-09Z):")
    assert "bedroom (day) captured" in line
    assert "bedroom (night) captured" in line
    assert "living room (day) 100%" in line
    assert "24 hours read" in line


def test_camera_supply_recent_line_keeps_an_incomplete_day_unknown(tmp_path):
    site = _supply_site(tmp_path, 18, bedroom=(10, 8), living=(10, 0))
    assert "UNKNOWN (feature store tail does not reach a day back)" in mt.camera_supply_recent_line(site, NOW)


def test_camera_supply_fails_closed_on_missing_thin_or_short_tail(tmp_path, monkeypatch):
    assert "UNKNOWN" in mt.camera_supply_line(str(tmp_path / "absent"), NOW)
    thin = _supply_site(tmp_path / "thin", 6)
    assert "only 6 retained hours" in mt.camera_supply_line(thin, NOW)
    # a bounded tail that starts inside the week cannot count the whole week
    monkeypatch.setattr(mt, "CAMERA_SUPPLY_TAIL_BYTES", 4096)
    site = _supply_site(tmp_path / "long", 900)
    line = mt.camera_supply_line(site, NOW)
    assert "does not reach a week back" in line


def _quiet_site(tmp_path, buckets):
    hh = tmp_path / "site" / "spatial" / "work" / "household"
    hh.mkdir(parents=True, exist_ok=True)
    (hh / "activity.json").write_text(json.dumps(
        {"generated_utc": "2026-11-13T23:49:00Z",
         "rooms": {"bedroom": {"buckets": buckets}, "living room": {"buckets": []}}}))
    return str(tmp_path / "site")


def test_bedroom_quiet_line_names_quietest_and_busiest_hour(tmp_path):
    buckets = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "bedroom quietest at 03Z" in line
    assert "busiest 06Z" in line
    assert "rhythm, not a person claim" in line


def test_bedroom_quiet_line_age_ignores_recent_bucket_without_activity(tmp_path):
    buckets = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    buckets.append({"utc": "23:45Z", "utc_iso": "2026-11-13T23:45:00+00:00", "activity": None})
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "newest 50 min old" in line


def test_bedroom_quiet_line_fails_closed(tmp_path):
    assert "UNKNOWN" in mt.bedroom_quiet_line(str(tmp_path / "absent"), NOW)
    thin = [{"utc": "10:00Z", "utc_iso": "2026-11-13T10:00:00+00:00", "activity": 0.01}] * 3
    assert "only 3 bedroom buckets" in mt.bedroom_quiet_line(_quiet_site(tmp_path, thin), NOW)


def test_bedroom_quiet_line_says_how_many_days_each_hour_rests_on(tmp_path):
    # Night hour 03Z is seen on one day only (the Mac sleeps most nights); 10-11Z on twelve.
    buckets = [{"utc": "03:00Z", "utc_iso": "2026-11-13T03:00:00+00:00", "activity": 0.001}]
    for i in range(12):
        for h in (10, 11):
            d = "2026-11-%02d" % (1 + i)
            buckets.append({"utc": "%02d:00Z" % h, "utc_iso": "%sT%02d:00:00+00:00" % (d, h),
                            "activity": 0.01 if h == 10 else 0.05})
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "days per hour 1-12" in line
    assert "03Z thinnest: 1 day" in line


def test_bedroom_quiet_line_counts_an_hour_without_a_usable_date_as_uncounted(tmp_path):
    # 05Z has buckets but no offset-aware utc_iso, so it rests on no recorded day.
    # It must not be read as 0 days and hidden inside the "1-12" range, nor be
    # silently dropped while 03Z is still named the thinnest hour.
    buckets = [{"utc": "03:00Z", "utc_iso": "2026-11-13T03:00:00+00:00", "activity": 0.001}]
    buckets.append({"utc": "05:00Z", "utc_iso": "not a date", "activity": 0.01})
    for i in range(12):
        for h in (10, 11):
            d = "2026-11-%02d" % (1 + i)
            buckets.append({"utc": "%02d:00Z" % h, "utc_iso": "%sT%02d:00:00+00:00" % (d, h),
                            "activity": 0.01 if h == 10 else 0.05})
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "days per hour 1-12 (1 hour uncounted)" in line
    assert "thinnest" not in line


def test_bedroom_quiet_line_names_weekday_vs_weekend_peak(tmp_path):
    # 4 weekday dates (Mon-Thu) peak at 11Z, 2 weekend dates (Sat-Sun) peak at 18Z
    buckets = []
    for d in ("2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12"):
        for h in range(24):
            buckets.append({"utc": "%02d:00Z" % h, "utc_iso": "%sT%02d:00:00+00:00" % (d, h),
                            "activity": 0.001 if h == 3 else (0.09 if h == 11 else 0.01)})
    for d in ("2026-11-07", "2026-11-08"):
        for h in range(24):
            buckets.append({"utc": "%02d:00Z" % h, "utc_iso": "%sT%02d:00:00+00:00" % (d, h),
                            "activity": 0.001 if h == 3 else (0.09 if h == 18 else 0.01)})
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "weekday peak 11Z vs weekend peak 18Z" in line


def test_bedroom_quiet_line_omits_rhythm_when_peaks_agree(tmp_path):
    buckets = []
    for d in ("2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-07", "2026-11-08"):
        for h in range(24):
            buckets.append({"utc": "%02d:00Z" % h, "utc_iso": "%sT%02d:00:00+00:00" % (d, h),
                            "activity": 0.001 if h == 3 else (0.09 if h == 11 else 0.01)})
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "weekday peak" not in line


def _quiet_site_two_rooms(tmp_path, bedroom_buckets, living_buckets):
    hh = tmp_path / "site" / "spatial" / "work" / "household"
    hh.mkdir(parents=True, exist_ok=True)
    (hh / "activity.json").write_text(json.dumps(
        {"generated_utc": "2026-11-13T23:49:00Z",
         "rooms": {"bedroom": {"buckets": bedroom_buckets},
                   "living room": {"buckets": living_buckets}}}))
    return str(tmp_path / "site")


def test_bedroom_quiet_line_names_living_room_contrast(tmp_path):
    # Bedroom quietest at 03Z; the living room's lowest median is at 00Z (min()
    # picks the first hour at the minimum when all hours share one day).
    bedroom = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    living = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                "activity": 0.001 if h == 0 else 0.02}
               for h in range(24)] * 2)
    line = mt.bedroom_quiet_line(_quiet_site_two_rooms(tmp_path, bedroom, living), NOW)
    assert "bedroom quietest at 03Z" in line
    assert "living room quietest at 00Z" in line


def test_bedroom_quiet_line_omits_contrast_when_hours_agree(tmp_path):
    # Both rooms quietest at 03Z: no contrast clause, the line stays as before.
    buckets = lambda quiet: ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                               "activity": 0.001 if h == quiet else (0.05 if h == 6 else 0.01)}
                              for h in range(24)] * 2)
    line = mt.bedroom_quiet_line(_quiet_site_two_rooms(tmp_path, buckets(3), buckets(3)), NOW)
    assert "living room quietest" not in line


def test_bedroom_quiet_line_omits_contrast_when_living_room_unknown(tmp_path):
    # Living room has too few buckets: the contrast stays UNKNOWN, not guessed.
    bedroom = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    line = mt.bedroom_quiet_line(_quiet_site_two_rooms(tmp_path, bedroom, []), NOW)
    assert "living room quietest" not in line
    assert "bedroom quietest at 03Z" in line

def test_bedroom_quiet_line_contrast_tail_is_age_then_living_hour(tmp_path):
    # Guards the argument order: once the living-room hour (02Z) filled the
    # "%.1f h old" slot and the sub-hour age filled "%02dZ", so the line read
    # "living room quietest at 00Z ... newest 2.0 h old" from a helper that
    # returned 02Z. A sub-hour age makes the two values distinguishable.
    bedroom = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    living = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                "activity": 0.001 if h == 2 else 0.02}
               for h in range(24)] * 2)
    line = mt.bedroom_quiet_line(_quiet_site_two_rooms(tmp_path, bedroom, living), NOW)
    assert "newest 50 min old" in line
    assert "living room quietest at 02Z" in line

def test_bedroom_quiet_line_dim_buckets_do_not_crown_quietest_hour(tmp_path):
    # Live 2026-12-15: bedroom 23Z median 0.0059 crowned quietest with 19/60
    # buckets dim (mean_luma < 20, motion unmeasurable); above-dim median is
    # 0.0118, so 16Z (0.0092) is quietest once dim buckets are excluded, as
    # the night-prior pooled median already excludes them (_activity_by_hour).
    buckets = []
    for _ in range(30):
        buckets.append({"utc": "23:00Z", "utc_iso": "2026-11-13T23:00:00+00:00",
                        "activity": 0.001, "mean_luma": 10.0})
    above_dim = ([{"utc": "23:00Z", "utc_iso": "2026-11-13T23:00:00+00:00",
                   "activity": 0.012, "mean_luma": 80.0}] * 30
                 + [{"utc": "16:00Z", "utc_iso": "2026-11-13T16:00:00+00:00",
                     "activity": 0.009, "mean_luma": 80.0}] * 30)
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets + above_dim), NOW)
    assert "bedroom quietest at 16Z" in line, line
    assert "bedroom quietest at 23Z" not in line, line


def test_bedroom_quiet_line_living_room_contrast_ignores_dim_buckets(tmp_path):
    # Live 2026-12-15: living-room 04Z median 0.0014 with 101/150 buckets dim;
    # above-dim quietest is 03Z. The contrast must not crown the dim hour.
    bedroom = ([{"utc": "%02d:00Z" % h, "utc_iso": "2026-11-13T%02d:00:00+00:00" % h,
                 "activity": 0.001 if h == 3 else (0.05 if h == 6 else 0.01)}
                for h in range(24)] * 2)
    living_dim = ([{"utc": "04:00Z", "utc_iso": "2026-11-13T04:00:00+00:00",
                    "activity": 0.001, "mean_luma": 10.0}] * 30)
    living_above = ([{"utc": "04:00Z", "utc_iso": "2026-11-13T04:00:00+00:00",
                      "activity": 0.020, "mean_luma": 80.0}] * 30
                    + [{"utc": "03:00Z", "utc_iso": "2026-11-13T03:00:00+00:00",
                        "activity": 0.005, "mean_luma": 80.0}] * 30)
    line = mt.bedroom_quiet_line(
        _quiet_site_two_rooms(tmp_path, bedroom, living_dim + living_above), NOW)
    assert "living room quietest" not in line, line  # 03Z agrees, no contrast drawn

def test_bedroom_quiet_line_postfix_mixed_bucket_counts(tmp_path):
    # Post-fix: a bucket with dim_pairs but measurable frame_pairs rests on
    # measurable pairs even when mean_luma < DIM_LUMA; mean-luma alone must
    # not drop it, or a lit hour dragged below 20 by dim frames vanishes.
    buckets = ([{"utc": "16:00Z", "utc_iso": "2026-11-13T16:00:00+00:00",
                 "activity": 0.009, "mean_luma": 10.0, "dim_pairs": 3, "frame_pairs": 5}] * 30
               + [{"utc": "06:00Z", "utc_iso": "2026-11-13T06:00:00+00:00",
                   "activity": 0.05, "mean_luma": 80.0, "dim_pairs": 0, "frame_pairs": 5}] * 30)
    line = mt.bedroom_quiet_line(_quiet_site(tmp_path, buckets), NOW)
    assert "bedroom quietest at 16Z" in line, line


def _audio_site(tmp_path, rows):
    hh = tmp_path / "site" / "spatial" / "work" / "household"
    hh.mkdir(parents=True, exist_ok=True)
    (hh / "audio.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return str(tmp_path / "site")


def test_audio_line_reports_speech_age_and_freshness(tmp_path):
    t = NOW.timestamp()
    rows = [{"t": t - 600, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t - 60, "room": "livingroom", "status": "HINT", "text": "never drawn"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert line == ("audio livingroom: speech 60 s ago; listener row 5 s old; "
                    "unheard 1439 min of the last 24 h; "
                    "wake-word hints 1 in 7d, newest 60 s ago (not a person claim)")
    assert "never drawn" not in line


def test_audio_line_names_how_much_of_the_day_was_unheard(tmp_path):
    # Rows every 30 s for 24 h with a 5-min hole: the line a person reads must
    # state the blind minutes, not let "listener row 5 s old" imply continuous
    # listening. A fully heard day with gaps under the threshold says nothing.
    t = NOW.timestamp()
    ws = int(t) - 24 * 3600
    tk = [x for x in range(ws, int(t) + 1, 30) if not (int(t) - 1200 < x < int(t) - 900)]
    rows = [{"t": x, "room": "livingroom", "status": "NO_SPEECH"} for x in tk]
    rows.append({"t": int(t) - 5, "room": "livingroom", "status": "NO_SPEECH"})
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "unheard 5 min of the last 24 h" in line
    heard = [{"t": x, "room": "livingroom", "status": "NO_SPEECH"}
             for x in range(ws, int(t) + 1, 30)]
    heard.append({"t": int(t) - 5, "room": "livingroom", "status": "NO_SPEECH"})
    assert "unheard" not in mt.audio_room_line(_audio_site(tmp_path / "heard", heard), NOW)


def test_audio_line_hint_count_excludes_rows_older_than_7d(tmp_path):
    t = NOW.timestamp()
    rows = [{"t": t - 8 * 86400, "room": "livingroom", "status": "HINT"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "wake-word hints 0 in 7d" in line


def test_audio_line_clamps_a_row_stamped_after_now(tmp_path):
    """A listener row written while the map renders is not a negative age.

    Live 2026-12-11 07:37Z: the map line read "listener row -3 s old" because
    the row's t landed after the map's NOW while the speech age was clamped.
    Both ages now clamp; a few seconds in the future reads 0 s, not a sign.
    """
    t = NOW.timestamp()
    rows = [{"t": t - 60, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t + 3, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "listener row 0 s old" in line and "-3 s" not in line


def test_audio_line_hint_count_reaches_past_the_freshness_tail(tmp_path):
    # A hint four days back sits far outside the ~1 h freshness tail but inside
    # the 7-day window: the count must come from the log scan, not the tail.
    t = NOW.timestamp()
    rows = [{"t": t - 4 * 86400, "room": "livingroom", "status": "HINT"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    site = _audio_site(tmp_path, rows)
    log = tmp_path / "site" / "spatial" / "work" / "household" / "audio.jsonl"
    with open(log, "a") as fh:
        for k in range(600):
            fh.write(json.dumps({"t": t - 3 * 86400 + k, "room": "bedroom",
                                 "status": "NO_SPEECH", "pad": "x" * 400}) + "\n")
    with open(log, "a") as fh:
        fh.write(json.dumps({"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}) + "\n")
    line = mt.audio_room_line(site, NOW)
    assert "wake-word hints 1 in 7d" in line


def test_audio_line_hint_scan_names_its_reach_when_capped(tmp_path, monkeypatch):
    t = NOW.timestamp()
    site = _audio_site(tmp_path, [{"t": t - 600, "room": "livingroom", "status": "NO_SPEECH"}])
    log = tmp_path / "site" / "spatial" / "work" / "household" / "audio.jsonl"
    with open(log, "a") as fh:
        for k in range(200):
            fh.write(json.dumps({"t": t - 200 - k, "room": "livingroom",
                                 "status": "NO_SPEECH", "pad": "x" * 400}) + "\n")
    with open(log, "a") as fh:
        fh.write(json.dumps({"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}) + "\n")
    monkeypatch.setattr(mt, "AUDIO_HINT_SCAN_BYTES", 4096)
    line = mt.audio_room_line(site, NOW)
    assert "7d cutoff not reached" in line
    assert "oldest scanned" in line


def test_audio_line_hint_count_counts_only_livingroom_hints(tmp_path):
    t = NOW.timestamp()
    rows = [{"t": t - 100, "room": "bedroom", "status": "HINT"},
            {"t": t - 90, "room": "livingroom", "status": "HINT"},
            {"t": t - 80, "room": "livingroom", "status": "SPOT_UNCONFIRMED"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "wake-word hints 1 in 7d" in line



def test_audio_line_hint_age_is_the_newest_hint(tmp_path):
    # Two hints 2 days apart: the age must come from the newer one, so "heard
    # yesterday" is not read as "heard a week ago".
    t = NOW.timestamp()
    rows = [{"t": t - 2 * 86400, "room": "livingroom", "status": "HINT"},
            {"t": t - 86400, "room": "livingroom", "status": "HINT"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "wake-word hints 2 in 7d, newest 24 h ago" in line

def test_audio_line_ignores_other_rooms_and_unconfirmed_status(tmp_path):
    t = NOW.timestamp()
    rows = [{"t": t - 30, "room": "bedroom", "status": "NO_HINT"},
            {"t": t - 20, "room": "livingroom", "status": "SPOT_UNCONFIRMED"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert line.startswith("audio livingroom: no speech in last")
    assert "listener row 5 s old" in line


def test_audio_line_fails_closed(tmp_path):
    assert "UNKNOWN" in mt.audio_room_line(str(tmp_path / "absent"), NOW)
    stale = [{"t": NOW.timestamp() - 900, "room": "livingroom", "status": "NO_SPEECH"}]
    assert "no fresh listener row" in mt.audio_room_line(_audio_site(tmp_path, stale), NOW)
    bad = [{"t": "yesterday", "room": "livingroom", "status": "NO_HINT"}]
    assert "UNKNOWN" in mt.audio_room_line(_audio_site(tmp_path, bad), NOW)

def test_audio_line_no_speech_age_is_bounded_by_the_tail(tmp_path):
    # The tail is 200 KB, about 70 min, so "no speech in last X" can only be
    # asserted for X. The living-room log holds speech thousands of seconds back
    # outside the tail: the line must not claim none in 51 h from a 70-min tail.
    t = NOW.timestamp()
    rows = [{"t": t - 300, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "no speech in last 5 min" in line
    assert "no speech in last 51 h" not in line

def test_audio_line_newest_dropped_names_last_analysed(tmp_path):
    # A fresh SILENT_OR_DROPPED row proves the listener is alive, not that its
    # audio was checked. When the newest row dropped at the energy gate, the
    # line names the last analysed row and bounds "no speech" by analysed
    # coverage (oldest analysed), not by the tail's oldest dropped row.
    t = NOW.timestamp()
    rows = [{"t": t - 600, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 300, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t - 120, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 5, "room": "livingroom", "status": "SILENT_OR_DROPPED"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "no speech in last 5 min" in line
    assert "listener row 5 s old" in line
    assert "dropped at gate" in line
    assert "last analysed 5 min ago" in line


def test_frame_audio_reserve_keeps_last_analysed_when_newest_dropped(tmp_path):
    # Live 2026-12-19 15:44Z: speech 15 min ago, listener row 4 s old, newest
    # segment dropped at the energy gate. Those three clauses filled MAX_WIDTH
    # exactly (100 chars) and the reserved pane row cut "last analysed 46 s
    # ago" -- the fact that separates a working listener from a stalled one.
    t = NOW.timestamp()
    rows = [{"t": x, "room": "livingroom", "status": "NO_SPEECH"}
            for x in range(int(t) - 24 * 3600, int(t) - 60, 30)]
    rows.append({"t": t - 900, "room": "livingroom", "status": "NO_HINT"})
    rows.append({"t": t - 46, "room": "livingroom", "status": "NO_SPEECH"})
    rows.append({"t": t - 20, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 220})
    rows.append({"t": t - 4, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 216})
    rows.sort(key=lambda r: r["t"])
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "last analysed 46 s ago" in line
    assert "dropped at gate" in line
    assert "unheard" not in line
    head = ["SENSES MAP  apartment, best guess (2026-12-19 15:44Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(22)]
    tail = ["+-- legend " + "-" * 60] + ["legend %d" % i for i in range(8)]
    derived = (["rssi vantages: redmi10 UNKNOWN; no usable poll for 2.9d",
                *textwrap.wrap(line, mt.MAX_WIDTH - 4, subsequent_indent="    ")]
               + ["derived filler %d" % i for i in range(10)])
    fitted = mt._fit_pane(head + derived + tail, head + derived + tail)
    audio_rows = [l for l in fitted if l.startswith("audio livingroom")]
    assert audio_rows, fitted
    assert "last analysed 46 s ago" in audio_rows[0], fitted
    assert "dropped at gate" in audio_rows[0], fitted
    assert all(len(l) <= mt.MAX_WIDTH for l in fitted), fitted


def test_audio_line_dropped_only_tail_says_no_analysed_audio(tmp_path):
    t = NOW.timestamp()
    rows = [{"t": t - 60, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 5, "room": "livingroom", "status": "SILENT_OR_DROPPED"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "newest segment dropped at the energy gate" in line
    assert "no analysed audio in tail" in line
    assert "last analysed" not in line

def test_audio_line_no_speech_names_sparse_analysed_gap_with_dropped(tmp_path):
    # Live 2026-12-13 05:58Z: "no speech in last 83 min" spanned analysed gaps
    # of 1351 s filled with 192 dropped segments, while rows ran every ~7 s.
    # The span reads as continuous checking unless the worst interior gap and
    # its dropped count are named.
    t = NOW.timestamp()
    rows = [{"t": t - 5000, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t - 4900, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t - 4000, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 3900, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 3800, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 3600, "room": "livingroom", "status": "NO_SPEECH"},
            {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "analysed gap up to 21 min inside that span (3 dropped segments)" in line


def test_audio_line_dense_analysed_and_listener_pause_stay_silent(tmp_path):
    t = NOW.timestamp()
    dense = [{"t": t - 30 - 7 * i, "room": "livingroom", "status": "NO_SPEECH"} for i in range(5)]
    line = mt.audio_room_line(_audio_site(tmp_path / "dense", dense), NOW)
    assert "analysed gap" not in line
    # A long analysed gap with no dropped rows inside is a listener pause,
    # already covered by the row-spacing clause -- not a dropped-gate gap.
    pause = [{"t": t - 5000, "room": "livingroom", "status": "NO_SPEECH"},
             {"t": t - 4900, "room": "livingroom", "status": "NO_SPEECH"},
             {"t": t - 100, "room": "livingroom", "status": "NO_SPEECH"},
             {"t": t - 93, "room": "livingroom", "status": "NO_SPEECH"},
             {"t": t - 5, "room": "livingroom", "status": "NO_SPEECH"}]
    line = mt.audio_room_line(_audio_site(tmp_path / "pause", pause), NOW)
    assert "analysed gap" not in line


def test_audio_line_dropped_row_quotes_the_median_dropped_level(tmp_path):
    # "Dropped as silence" read as a quiet room while the mic floor sits at the
    # RMS 300 gate (tail median 232). The line names the median dropped level so
    # a reader can tell a floor-level drop from a genuinely silent one.
    t = NOW.timestamp()
    rows = [{"t": t - 400, "room": "livingroom", "status": "NO_SPEECH", "rms": 900},
            {"t": t - 300, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 210},
            {"t": t - 200, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 240},
            {"t": t - 100, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 270},
            {"t": t - 5, "room": "livingroom", "status": "SILENT_OR_DROPPED", "rms": 250}]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "dropped rows here median RMS 245 (gate 300)" in line
    # A row without a level keeps the plain wording instead of an empty median.
    bare = [{"t": t - 60, "room": "livingroom", "status": "SILENT_OR_DROPPED"},
            {"t": t - 5, "room": "livingroom", "status": "SILENT_OR_DROPPED"}]
    assert "median RMS" not in mt.audio_room_line(_audio_site(tmp_path / "bare", bare), NOW)

def test_audio_line_stale_row_names_analysis_backlog(tmp_path):
    t = NOW.timestamp()
    site = _audio_site(tmp_path, [{"t": t - 900, "room": "livingroom", "status": "NO_SPEECH"}])
    hh = Path(site) / "spatial" / "work" / "household"
    with open(hh / "audio-listener-status.json", "w", encoding="utf-8") as fh:
        json.dump({"t": t - 5, "state": "LISTENING", "coverage_captured": 0.997,
                   "coverage": 0.681}, fh)
    line = mt.audio_room_line(site, NOW)
    assert line == ("audio livingroom UNKNOWN (no fresh listener row; "
                    "mic capture 100%, analysis 68% (analysis behind)); "
                    "unheard 1440 min of the last 24 h")


def test_audio_line_stale_row_without_fresh_listener_stays_plain(tmp_path):
    t = NOW.timestamp()
    site = _audio_site(tmp_path, [{"t": t - 900, "room": "livingroom", "status": "NO_SPEECH"}])
    hh = Path(site) / "spatial" / "work" / "household"
    for doc in ({"t": t - 300, "state": "LISTENING", "coverage_captured": 0.997, "coverage": 0.681},
                {"t": t - 5, "state": "STOPPED", "coverage_captured": 0.997, "coverage": 0.681},
                {"t": t - 5, "state": "LISTENING", "coverage_captured": 0.6, "coverage": 0.68}):
        with open(hh / "audio-listener-status.json", "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        assert mt.audio_room_line(site, NOW) == (
            "audio livingroom UNKNOWN (no fresh listener row); unheard 1440 min of the last 24 h")


def test_audio_line_names_an_active_household_stop(tmp_path):
    # A stop writes no listener rows, so a stale row alone reads like a dead listener.
    t = NOW.timestamp()
    site = _audio_site(tmp_path, [{"t": t - 1500, "room": "livingroom", "status": "NO_HINT"}])
    hh = Path(site) / "spatial" / "work" / "household"
    until = t + 1800
    (hh / "audio-suspend.json").write_text(json.dumps({"until": until, "reason": "stop"}))
    line = mt.audio_room_line(site, NOW)
    assert line.startswith("audio livingroom UNKNOWN (no fresh listener row; capture suspended")
    assert "until %s" % time.strftime("%H:%MZ", time.gmtime(until)) in line
    # Counterexample: an expired stop is not an explanation, and an unreadable record is
    # not evidence of one either.
    for doc in ({"until": t - 1}, {"until": "later"}, {}):
        (hh / "audio-suspend.json").write_text(json.dumps(doc))
        assert mt.audio_room_line(site, NOW) == (
            "audio livingroom UNKNOWN (no fresh listener row); unheard 1440 min of the last 24 h")


def test_audio_line_names_measured_row_spacing_for_a_slow_cycle(tmp_path):
    # Row t is the segment start and rows appear only when a cycle ends, so a 100 s age
    # with rows 90 s apart is one slow cycle; without the spacing a reader cannot tell
    # that from a listener that stopped.
    t = NOW.timestamp()
    rows = [{"t": t - 100 - 90 * i, "room": "livingroom", "status": "NO_HINT"} for i in range(5)]
    line = mt.audio_room_line(_audio_site(tmp_path, rows), NOW)
    assert "listener row 100 s old" in line and "rows 90 s apart here" in line


def test_audio_line_omits_spacing_when_rows_are_fast_or_too_few(tmp_path):
    t = NOW.timestamp()
    fast = [{"t": t - 20 - 7 * i, "room": "livingroom", "status": "NO_HINT"} for i in range(5)]
    assert "apart here" not in mt.audio_room_line(_audio_site(tmp_path / "fast", fast), NOW)
    # Two rows have one gap, not a middle gap: cadence stays UNKNOWN, not assumed.
    thin = [{"t": t - 100, "room": "livingroom", "status": "NO_HINT"},
            {"t": t - 190, "room": "livingroom", "status": "NO_HINT"}]
    line = mt.audio_room_line(_audio_site(tmp_path / "thin", thin), NOW)
    assert "listener row 100 s old" in line and "apart here" not in line


def test_row_cadence_is_the_median_gap_and_ignores_a_long_pause():
    assert mt.row_cadence([0, 7, 14, 400, 407]) == 7
    assert mt.row_cadence([0, 10, 30]) == 15  # even count: mean of the two middle gaps (10, 20)
    assert mt.row_cadence([5, 5]) is None


def test_model_from_site_adds_audio_line(tmp_path):
    t = NOW.timestamp()
    site = _audio_site(tmp_path, [{"t": t - 5, "room": "livingroom", "status": "NO_HINT"}])
    model = mt.model_from_site(site, NOW)
    assert any(s.startswith("audio livingroom: speech") for s in model["status"])


def _write_rssi_history(site, rows):
    path = Path(site) / "senses" / "map" / "rssi-history.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _rssi_row(t_s, redmi_age, station_age):
    at = datetime.datetime.fromtimestamp(t_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"at": at, "vantages": [
        {"vantage": "redmi10", "rssi": -50, "rssi_age_s": redmi_age, "reason": None, "ble_sightings": "0"},
        {"vantage": "router-station", "rssi": -30, "rssi_age_s": station_age, "reason": None, "ble_sightings": None},
    ]}


def test_vantage_freshness_clause_names_each_vantage(tmp_path):
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [
        _rssi_row(t - 600, 30, 100),
        _rssi_row(t - 300, 5000, 200),   # redmi10 stale, router-station fresh
        _rssi_row(t - 60, 25, 150),
    ])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert line == ("rssi vantages: redmi10 past 85s (60s bound): 3% last hour, 66% fresh at poll, "
                    "median 30s; router-station current 3min (450s bound): 19% last hour, "
                    "100% fresh at poll, median 2min; note3 UNKNOWN (no rows)")


def test_vantage_freshness_judges_each_vantage_by_its_own_bound(tmp_path):
    # The router polls every ~5.6 min: a 200 s old row is normal there and stale for the phone.
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 61, 200), _rssi_row(t - 60, 30, 451)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert line == ("rssi vantages: redmi10 past 90s (60s bound): 2% last hour, 50% fresh at poll, "
                    "median 45s; router-station past 8min (450s bound): 14% last hour, "
                    "50% fresh at poll, median 5min; note3 UNKNOWN (no rows)")


def test_vantage_stale_starts_at_two_bounds(tmp_path):
    # Live 2026-12-15 00:15Z: "router-station stale 372s (330s bound): 94% last
    # hour" read as a dead vantage on a healthy ~336 s poll cadence. One bound
    # past is the race before the next poll ("past"); a full missed
    # interval (>= 2 bounds) is the first age that reads "stale". The word
    # is one syllable ("past", not "past bound"): the 2-row pane-fit test
    # below shows the longer form wraps the live line to 3 rows.
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 120, 901)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 stale 3min (60s bound)" in line
    assert "router-station stale 16min (450s bound)" in line
    assert " past " not in line


def test_vantage_freshness_names_latest_failed_poll_as_unknown(tmp_path):
    t = NOW.timestamp()
    row = _rssi_row(t - 60, 30, 150)
    failed = {"at": datetime.datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "vantages": [{"vantage": "redmi10", "rssi": "UNKNOWN", "rssi_age_s": 30},
                           {"vantage": "router-station", "rssi": "UNKNOWN", "rssi_age_s": None}]}
    _write_rssi_history(tmp_path, [row, failed])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    # The failed poll is one attempt of two: it must lower the share, not vanish from the denominator.
    assert ("router-station UNKNOWN (450s bound): 5% last hour, 50% fresh at poll (1 no value), "
            "median 2min") in line
    # The redmi10 newest poll is itself an aged UNKNOWN (age 30, no value): dead, not current.
    assert "redmi10 UNKNOWN (60s bound)" in line


def test_vantage_median_age_shows_typical_age_beside_the_share(tmp_path):
    # A healthy router row is often over the 330 s bound when it is written, because the
    # bound is under two polls: the share says "not fresh" while the median says ordinary.
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 600, 40, 170), _rssi_row(t - 300, 45, 175),
                                   _rssi_row(t - 60, 50, 180)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert ("router-station current 4min (450s bound): 21% last hour, 100% fresh at poll, "
            "median 2min") in line


def test_vantage_coverage_is_time_weighted_over_the_last_hour(tmp_path):
    # Same poll-time ages, written at different times: the poll-time share cannot
    # tell them apart, the hourly coverage must. A row written 10 min ago with a
    # 30 s age was fresh when written and covers 60 s of the last hour, not the
    # whole hour a read-time row count on a 7d window would hide.
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 600, 30, 100), _rssi_row(t - 60, 30, 100)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10" in line and "100% fresh at poll" in line
    assert "3% last hour" in line
    assert mt._fresh_coverage([t - 3700], 330, t) == 230 / 3600  # source before window covers its head
    assert mt._fresh_coverage([t - 200, t - 200], 330, t) == 200 / 3600  # duplicate polls collapse
    assert mt._fresh_coverage([], 330, t) is None


def test_vantage_freshness_names_the_gap_after_skipped_polls(tmp_path):
    # 2026-12-12 18:40Z live: the router skipped 18:30-18:39Z on its own read limit. The newest
    # poll had no age, so the line said bare UNKNOWN beside "82% last hour, median 2 min" -- a
    # reader could not tell a skipped poll from a dead vantage. Past two polls the gap is named.
    t = NOW.timestamp()
    rows = [_rssi_row(t - 1500, 30, 100)]
    for k in range(4):
        row = _rssi_row(t - 1200 + 300 * k, 30, None)
        rows.append(row)
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    # the last usable poll's source is t-1600 (row t-1500 with age 100), 26 min before NOW
    assert "router-station UNKNOWN; no usable poll for 26 min (450s bound)" in line
    # One failed poll right after a usable one is the ordinary race: keep the short word.
    rows = [_rssi_row(t - 60, 30, 100), _rssi_row(t - 30, 30, None)]
    _write_rssi_history(tmp_path, rows)
    assert "router-station UNKNOWN (450s bound)" in mt.vantage_freshness_clause(str(tmp_path), NOW)


def test_vantage_freshness_aged_unknown_is_not_current(tmp_path):
    # Live shape 2026-12-15: aged rows can be UNKNOWN with a fresh age ("device not in
    # router client list", 360 rows/7d in runs to 287 min; phone lag/stale rows likewise).
    # Freshness judged on age alone read "router-station current 45s" while Redmi-10 was
    # absent from every poll. The newest poll being dead names the gap since the last
    # usable poll past two poll intervals; one aged-UNKNOWN poll stays bare UNKNOWN, and
    # a usable row after it restores current.
    t = NOW.timestamp()
    def station(at_s, age, value, reason=None):
        at = datetime.datetime.fromtimestamp(at_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "vantages": [
            {"vantage": "router-station", "rssi": value, "rssi_age_s": age, "reason": reason}]}
    absent = "device not in router client list"
    # Usable poll 30 min ago; absent polls since (fresh ages, every ~90 s to t-30).
    rows = [station(t - 1800, 100, -30)]
    rows += [station(t - 30 - 90 * i, 45, "UNKNOWN", absent) for i in range(18)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station UNKNOWN; no usable poll for 31 min (450s bound)" in line, line
    assert "current" not in line.split("router-station")[1].split(";")[0], line
    # One aged-UNKNOWN poll right after a usable one stays short (ordinary race).
    rows = [station(t - 120, 60, -30), station(t - 30, 45, "UNKNOWN", absent)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station UNKNOWN (450s bound)" in line, line
    assert "no usable poll for" not in line, line
    # A usable row after the aged-UNKNOWN run restores the age verdict.
    rows = [station(t - 1800, 100, -30), station(t - 900, 45, "UNKNOWN", absent),
            station(t - 60, 100, -31)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station current 2min" in line, line
    # Phone lag/stale aged UNKNOWNs (rssi UNKNOWN with an age) are dead sources too:
    # a stale phone vantage already reads stale by age, but must not count fresh.
    rows = [station(t - 60, 449500, "UNKNOWN", "newest RSSI row is 449473.2 s old")]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "0% fresh" not in line and "no usable RSSI in 7d; polls present" in line, line

def test_vantage_freshness_unavailable_is_dead_not_a_fresh_source(tmp_path):
    # Live 2026-12-15 12:13-13:01Z: 26 redmi10 polls carried rssi
    # "UNAVAILABLE" ("phone reports disconnected") with fresh ages ~30 s.
    # Counting them as usable sources read "past 102s: 42% last hour, 12%
    # fresh" while value coverage was ~1% and the core line said
    # "redmi10 unavailable: phone reports disconnected". UNAVAILABLE is a
    # fresh timestamp with no dBm: dead like UNKNOWN, but the word stays
    # so the reader sees the phone itself reported it.
    t = NOW.timestamp()
    def phone(at_s, age, value):
        at = datetime.datetime.fromtimestamp(at_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "vantages": [
            {"vantage": "redmi10", "rssi": value, "rssi_age_s": age,
             "reason": "phone reports disconnected" if value == "UNAVAILABLE" else None}]}
    rows = [phone(t - 1800, 30, -50)]
    rows += [phone(t - 30 - 90 * i, 30, "UNAVAILABLE") for i in range(18)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 UNAVAILABLE; no usable poll for 30 min (60s bound)" in line, line
    assert " past " not in line and " current " not in line, line
    # Fresh share and hourly coverage count values only: 1 of 19 polls.
    assert "1% last hour, 5% fresh at poll (18 no value)" in line, line
    # One UNAVAILABLE poll right after a usable one stays short.
    rows = [phone(t - 120, 30, -50), phone(t - 30, 30, "UNAVAILABLE")]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 UNAVAILABLE (60s bound)" in line, line
    assert "no usable poll for" not in line.split("redmi10")[1].split(";")[0], line
    # A value after the UNAVAILABLE run restores the age verdict.
    rows = [phone(t - 1800, 30, -50), phone(t - 900, 30, "UNAVAILABLE"),
            phone(t - 30, 25, -52)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 current 55s" in line, line


def test_vantage_with_only_hour_old_dead_polls_renders_no_share(tmp_path):
    # len(ages) on a vantage whose usable rows all sit outside the hour: ages is
    # None while a dead poll in the hour keeps the latest_aged verdict reachable.
    # It raised TypeError and the whole vantages line vanished from the map.
    t = NOW.timestamp()
    rows = [_rssi_row(t - 7200, 30, 100)]            # usable, but 2 h old
    rows += [_rssi_row(t - 60 * k - 30, None, None) for k in range(3)]  # dead polls in the hour
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 UNKNOWN; no usable poll for 2 h; fresh share UNKNOWN (no numeric ages; 3 rows with no value)" in line, line

def test_vantage_dead_verdict_carries_no_median_or_hole(tmp_path):
    # Live 2026-12-15 16:00Z: redmi10 read "UNKNOWN; no usable poll for
    # 58 min (60s bound): 1% last hour, 5% fresh (16 no value), median
    # 30 s" -- the median was the single numeric age (30.9 s) at the hour
    # edge, 17 dead polls behind it. Coverage/fresh already say dead; a
    # poll-time median (or hole) beside the gap reads as a live stream.
    t = NOW.timestamp()
    def phone(at_s, age, value):
        at = datetime.datetime.fromtimestamp(at_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "vantages": [
            {"vantage": "redmi10", "rssi": value, "rssi_age_s": age,
             "reason": None if value != "UNAVAILABLE" else "phone reports disconnected"}]}
    rows = [phone(t - 3480, 31, -47)]
    rows += [phone(t - 120 - 120 * i, 30, "UNKNOWN") for i in range(16)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 UNKNOWN; no usable poll for 58 min (60s bound)" in line, line
    assert ", median" not in line.split("router-station")[0], line
    assert ", hole" not in line.split("router-station")[0], line

def test_vantage_poll_shares_are_last_hour_not_7d(tmp_path):
    # Live 2026-12-15 13:47Z: "redmi10 past 115s: 33% last hour, 9% fresh
    # (3768 no value)". The 33% is time-weighted over the last hour; the
    # 9% and the 3768 counted 7 days of polls (3650 UNKNOWN when Redmi10
    # was stale for days). The last hour alone was 20 fresh values of
    # 27 polls. Poll shares and the no-value count now live in the same
    # hour as coverage; the 7d scan still supplies the latest verdict.
    t = NOW.timestamp()
    def phone(at_s, age, value):
        at = datetime.datetime.fromtimestamp(at_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "vantages": [
            {"vantage": "redmi10", "rssi": value, "rssi_age_s": age,
             "reason": None if value != "UNAVAILABLE" else "phone reports disconnected"}]}
    rows = [phone(t - 72 * 3600 - 60 * i, 30, "UNKNOWN") for i in range(20)]
    rows += [phone(t - 1800, 30, -50), phone(t - 900, 30, "UNAVAILABLE"),
             phone(t - 60, 25, -51)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "66% fresh at poll (1 no value)" in line, line
    # No usable poll inside the hour: the no-value count is the hour's
    # attempts, not the 7d dead run, while the verdict still ages.
    rows = [phone(t - 7200, 30, -50)]
    rows += [phone(t - 1700 - 60 * i, 30, "UNAVAILABLE") for i in range(3)]
    rows += [phone(t - 72 * 3600 - 60 * i, 30, "UNKNOWN") for i in range(5)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "UNAVAILABLE; no usable poll for" in line, line
    assert "fresh share UNKNOWN (no numeric ages; 3 rows with no value)" in line, line


def test_vantage_freshness_clause_fails_closed(tmp_path):
    assert mt.vantage_freshness_clause(str(tmp_path / "absent"), NOW) == \
        "rssi vantages UNKNOWN (rssi-history unreadable)"
    _write_rssi_history(tmp_path, [])
    assert mt.vantage_freshness_clause(str(tmp_path), NOW) == \
        "rssi vantages UNKNOWN (no vantage rows in 7d)"
    # malformed JSON line -> whole file UNKNOWN
    p = tmp_path / "senses" / "map" / "rssi-history.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json\n", encoding="utf-8")
    assert "UNKNOWN" in mt.vantage_freshness_clause(str(tmp_path), NOW)


def test_vantage_freshness_distinguishes_failed_polls_from_no_rows(tmp_path):
    t = NOW.timestamp()
    at = datetime.datetime.fromtimestamp(t - 60, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_rssi_history(tmp_path, [{"at": at, "vantages": [
        {"vantage": "redmi10", "rssi": "UNKNOWN", "rssi_age_s": 30},
        {"vantage": "router-station", "rssi": "UNKNOWN", "rssi_age_s": None}]}])
    assert mt.vantage_freshness_clause(str(tmp_path), NOW) == \
        "rssi vantages UNKNOWN (no usable RSSI in 7d; polls present)"


def test_vantage_freshness_clause_missing_vantage_is_unknown(tmp_path):
    t = NOW.timestamp()
    at = datetime.datetime.fromtimestamp(t - 60, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_rssi_history(tmp_path, [{"at": at, "vantages": [
        {"vantage": "redmi10", "rssi": -50, "rssi_age_s": 30}]}])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "redmi10 past 90s (60s bound): 1% last hour, 100% fresh at poll" in line
    assert "router-station UNKNOWN (no rows)" in line

def test_vantage_freshness_names_note3_with_its_own_bound(tmp_path):
    t = NOW.timestamp()
    def row(at_s, note3_age, note3_rssi=-15):
        at = datetime.datetime.fromtimestamp(at_s, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"at": at, "vantages": [
            {"vantage": "note3", "rssi": note3_rssi, "rssi_age_s": note3_age, "reason": None}]}
    _write_rssi_history(tmp_path, [row(t - 60, 40), row(t - 30, 30)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "note3 current 60s (180s bound)" in line, line
    assert "100% fresh at poll" in line, line
    _write_rssi_history(tmp_path, [row(t - 60, 400)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "note3 stale 7min (180s bound)" in line, line


def test_vantage_age_is_banded_like_its_median(tmp_path):
    # Live 2026-12-16 05:20Z: "router-station current 309s (330s bound): ...
    # median 2min; note3 current 163s ... 100% fresh, median" — the age in
    # raw seconds beside its own banded median. Sub-2-min ages stay in
    # seconds; the bound stays raw seconds (the reader's own threshold).
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 30, 150)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station current 3min (450s bound)" in line, line
    assert "redmi10 past 90s (60s bound)" in line, line
    assert "current 210s" not in line and "past 444s" not in line, line
    # Hours-long stale stays decimal hours, not raw seconds or "11h".
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 30, 40000)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station stale 11.1h (450s bound)" in line, line
    # Multi-day stale bands to days like the legend; _age_text shares the band.
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 30, 200000)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station stale 2.3d (450s bound)" in line, line
    assert mt._age_text(30 * 3600) == "30 h"
    assert mt._age_text(49 * 3600) == "2.0d"
    assert mt._age_text(72 * 3600) == "3.0d"
    assert mt._age_text(100 * 3600) == "4.2d"


def test_vantage_names_an_interior_hole_in_a_dense_poll_stream(tmp_path):
    # The live outage shape (2026-12-12 18:30-18:41Z): regular router polls, two
    # failed reads, so a long uncovered run sits between polls. Coverage is under
    # 90% and the run is past the ordinary race (1.5x the 450 s bound), so the hole
    # is named with where it ended instead of the median.
    t = NOW.timestamp()
    rows = [_rssi_row(t - 2000, 30, 100), _rssi_row(t - 1664, 30, 100),
            _rssi_row(t - 1328, 30, 100), _rssi_row(t - 60, 30, 100)]
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "router-station" in line
    assert ", hole 13 min to " in line
    assert "median" not in line.split("router-station")[1]


def test_vantage_does_not_name_a_hole_in_a_sparse_history(tmp_path):
    # Two rows an hour apart are a thin history, not an outage: the uncovered run
    # is real but the stream is not a poll stream, so the median stays.
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 1200, 20, 200), _rssi_row(t - 60, 20, 200)])
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    assert "hole" not in line
    assert "median 3min" in line


def test_vantage_median_units_stay_compact_at_live_widths(tmp_path):
    # Live 2026-12-16 01:00Z: all three vantages live/dead, clause 276 chars.
    # Spaced "median 31 s" wrapped the unit onto a lone fourth row ("s")
    # and the pane cut showed "median 31" unitless. Compact units wrap the
    # clause to 3 rows ending in a complete median.
    import textwrap
    t = NOW.timestamp()
    rows = []
    for k in range(30):                       # router + note3 live, ~2 min apart
        rows.append({"at": datetime.datetime.fromtimestamp(t - 1800 + 120 * k, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "vantages": [
                         {"vantage": "redmi10", "rssi": -50, "rssi_age_s": 30 + k, "reason": None, "ble_sightings": "0"},
                         {"vantage": "router-station", "rssi": -30, "rssi_age_s": 150, "reason": None, "ble_sightings": None},
                         {"vantage": "note3", "rssi": -15, "rssi_age_s": 35, "reason": None, "ble_sightings": None}]})
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    wrapped = textwrap.wrap(line, mt.MAX_WIDTH - 4, subsequent_indent="    ")
    assert len(wrapped) <= 3, wrapped
    assert wrapped[-1].rstrip().endswith(("median 35s", "median 2min", "median 30s")), wrapped
    assert "median 35 s" not in line and "median 2 min" not in line


def test_longest_hole_ignores_window_edges():
    t = 100000.0
    # one source mid-window: the start edge gap is not an outage
    assert mt._longest_hole([t - 1800], 330, t) is None
    # two sources with a 500 s interior gap
    assert mt._longest_hole([t - 1800, t - 970], 330, t) == (500, t - 970)
    assert mt._longest_hole([], 330, t) is None


def test_model_from_site_adds_vantage_line(tmp_path):
    t = NOW.timestamp()
    _write_rssi_history(tmp_path, [_rssi_row(t - 60, 25, 150)])
    model = mt.model_from_site(str(tmp_path), NOW)
    assert any(s.startswith("rssi vantages:") for s in model["status"])


def test_frame_fits_the_pane_and_keeps_the_tiles_and_legend():
    # Live 2026-12-12 09:47Z: the frame was 83 rows, so the tile map scrolled
    # off the 42-row pane and only the status tail was visible. The frame now
    # fits 41 rows with the tiles, the core status and the legend intact, and
    # the derived-detail cut named in the pane.
    model = _model(_state(FRESH_ILYA), phone={"age_s": 5.0, "status": "ok",
                                              "collector_t": NOW.timestamp() - 10})
    for i in range(30):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    # derived lines in the live frame follow the core status; mirror that by
    # inserting them after the rssi-vantages marker the fit looks for.
    model["status"].insert(3, "rssi vantages: derived detail follows")
    text = mt.frame(model, NOW, color=False)
    lines = text.splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert all(len(l) <= mt.MAX_WIDTH for l in lines), lines
    assert lines[0].startswith("SENSES MAP"), lines
    assert any("living room" in l for l in lines), lines
    assert any("cut to fit the pane" in l for l in lines), lines
    assert any(l.startswith("+-- legend") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines


def test_frame_keeps_note3_silent_line_above_the_cut():
    # Live 10:50Z: after shortening the phone clauses, the Note3 silent
    # (RED) core line must survive the 41-row fit, not hide below the cut.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.2 days (light and RSSI)"},
             "note3_sample_age_s": 240.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale (65.0h ago) (< 60s bound); fresh at poll in 38% of 4273 rows (median 7 h; 0% last hour); router-station current (139s ago) (< 450s bound); fresh at poll in 92% of 4273 rows (median 2 min; 95% last hour)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    text = mt.frame(model, NOW, color=False)
    lines = text.splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("phone Note3 body app silent") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines


def test_frame_keeps_rssi_vantages_line_above_the_cut():
    # Live 12:30Z: the vantages line sat 12th of 13 derived lines, so the
    # 41-row cut hid it entirely while the stale Redmi core line showed; a
    # reader could not tell whether the router vantage was answering.
    # It now leads the derived lines (see test_frame_keeps_note3_... for the
    # same live phone fixture) and must survive above the cut.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.3 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale (65.0h ago) (< 60s bound); fresh at poll in 38% of 4273 rows (median 7 h; 0% last hour); router-station current (139s ago) (< 450s bound); fresh at poll in 92% of 4273 rows (median 2 min; 95% last hour)")
    model["status"].append("night prior 21-05Z derived detail follows")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    text = mt.frame(model, NOW, color=False)
    lines = text.splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any("router-station current" in l for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines

def test_frame_keeps_bedroom_attempt_line_above_the_cut():
    # Live 2026-12-12 16:19Z: derived budget was 3 rows and the 3-row
    # vantages line consumed it, so the bedroom attempt line (the evidence
    # for the core camera ages) never showed in the 41-row pane, even after
    # promotion to second. The attempt block is now reserved whole above
    # the cut; vantages fills the remaining rows in order.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale (68.7h ago) (< 60s bound); fresh at poll in 38% of 4273 rows (median 7 h; 0% last hour); router-station current (139s ago) (< 450s bound); fresh at poll in 92% of 4273 rows (median 2 min; 95% last hour)")
    model["status"].append("latest bedroom camera attempt 11 s ago: UNKNOWN (Mac connection unavailable during source upload; last usable image 49 min ago)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines

def test_frame_keeps_audio_verdict_above_the_cut():
    # Live 2026-12-15 11:03Z: the audio line sat 12th in derived order and
    # the pane cut it whole ("35 derived rows cut ... audio"), so the
    # senses window said nothing about the listener. Its first row (speech
    # age + listener row age) is now reserved after vantages; the
    # phone-history line moved core -> derived to fund that row. The
    # attempt line and vantages head must still survive.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    assert model["phone_history"].startswith("phone history:")
    assert not any(s.startswith("phone history") for s in model["status"])
    model["status"].append("rssi vantages: redmi10 stale (68.7h ago) (< 60s bound); fresh at poll in 38% of 4273 rows (median 7 h; 0% last hour); router-station current (139s ago) (< 450s bound); fresh at poll in 92% of 4273 rows (median 2 min; 95% last hour)")
    model["status"].append("latest bedroom camera attempt 11 s ago: image captured")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room); bedroom camera 59% unavailable); window mean luma 37, activity 0.003")
    model["status"].append("audio livingroom: speech 19 s ago; listener row 11 s old; wake-word hints 40 in 7d, newest 47 s ago (not a person claim)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("audio livingroom: speech") for l in lines), lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any(l.startswith("night prior") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines

def test_frame_audio_reserve_survives_three_row_vantages():
    # Live 2026-12-15 14:57Z: the vantages clause, lengthened by the note3
    # vantage, wraps to 3 rows and at the 4-row derived budget (attempt 1 +
    # vantages 3) the greedy vantages fill consumed the whole room, so the
    # audio and night first-row reserves below it could never fire: the
    # pane truncated vantages mid-clause ("note3 ... hole") and showed no
    # audio line at all. The reserves are now priced into the vantages cap
    # before the fill. Pin the live shape: attempt + vantages head + audio
    # row 1 + night row 1 survive; the vantages tail falls to the named cut.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 past 108s (60s bound): 26% last hour, 70% fresh (4 no value), median 32 s; router-station current 151s (450s bound): 70% last hour, 85% fresh (3 no value), hole 17 min to 14:44Z; note3 current 131s (180s bound): 68% last hour, 90% fresh (2 no value), hole 13 min to 14:43Z")
    model["status"].append("latest bedroom camera attempt 2 min ago: image captured")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room)); window mean luma 37, activity 0.003")
    model["status"].append("audio livingroom: speech 56 s ago; listener row 0 s old; wake-word hints 43 in 7d, newest 3 h ago (not a person claim)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("audio livingroom: speech") for l in lines), lines
    assert any(l.startswith("night prior") for l in lines), lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any("derived rows cut" in l for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines

def test_frame_audio_reserve_keeps_unheard_clause_and_whole_clauses():
    # Live 2026-12-16 13:57Z (pin 08182c624): the audio row was reserved as
    # its first wrapped row only, which split mid-clause at "dropped at the
    # energy" and pushed the day's unheard minutes (row 2) behind the cut.
    # The reserved row now keeps whole "; " clauses up to MAX_WIDTH, so the
    # speech age, listener age and unheard minutes all survive on row 1.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 current 45s (60s bound): 36% last hour, 88% fresh (3 no value), median 30s; router-station current 3min (450s bound): 86% last hour, 92% fresh (2 no value), median 2min; note3 current 59s (180s bound): 83% last hour, 92% fresh (2 no value), hole 8 min to 13:15Z")
    model["status"].append("latest bedroom camera attempt 60 s ago: image captured")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.003 (pooled median; 75% living room); bedroom camera 60% unavailable; window mean luma 38, activity 0.004; darkest near-ties, 04Z 18")
    model["status"].append("audio livingroom: speech 67 s ago; listener row 4 s old; unheard 96 min of the last 24 h; newest segment dropped at the energy gate; last analysed 34 s ago; dropped rows here median RMS 257 (gate 300); wake-word hints 54 in 7d, newest 71 min ago (not a person claim)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    audio = [l for l in lines if l.startswith("audio livingroom")]
    assert audio and audio[0] == ("audio livingroom: speech 67 s ago; listener row 4 s old; "
                                  "unheard 96 min of the last 24 h"), lines
    assert all(len(l) <= mt.MAX_WIDTH for l in lines), lines
    assert not any(l.endswith(" at the energy") for l in lines), lines


def test_frame_keeps_full_vantages_tail_when_attempt_line_shows():
    # Live 2026-12-12 17:08Z: the attempt line showed (1 row) but the
    # 3-row vantages line was truncated to 2 rows -- its last clause
    # "(median 2 min; 97% last hour)" fell below the cut, so a reader
    # saw the router was current but not how fresh it had been all hour.
    # The fix shortens the core RSSI leave-one-out suffix by one wrapped
    # row (map_render "correct, majority baseline" -> ", majority"),
    # freeing budget 4: attempt 1 + full vantages 3. Pin the tail, not
    # just the vantages head: a head-only check passes while truncated.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.5 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": ("rssi (Redmi10): UNKNOWN, redmi10 stale: newest RSSI row is "
        "249995.4 s old after the 23.7 s phone clock lag (stale > 60 s); "
        "leave-one-out 0/3, majority 0.33 (all 3 labels -60 dBm, no room spread)")}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale (69.5h ago) (< 60s bound); fresh at poll in 38% of 4274 rows (median 7 h; 0% last hour); router-station current (309s ago) (< 450s bound); fresh at poll in 92% of 4274 rows (143 rows with no age) (median 2 min; 97% last hour)")
    model["status"].append("latest bedroom camera attempt 4 min ago: image captured")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any("97% last hour" in l for l in lines), lines
    assert any(l.startswith("phone Note3 body app silent") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines

def test_frame_keeps_each_vantage_start_above_the_cut():
    # Live 2026-12-15 16:25Z: the vantages clause (298 chars, 4 wrapped
    # rows) was capped at 2 rows after the attempt (1) and the audio
    # (1) + night-pooled (2) reserves, so the pane showed the redmi10
    # head and a router fragment cut mid-parenthetical while the only
    # live vantage, note3, was invisible whole. One wrapped row per
    # vantage present is now reserved before non-start rows; when the
    # three starts exceed the original cap they expand into the
    # night-prior second (pooled) row, keeping its first row.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 62.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 UNAVAILABLE; no usable poll for 84 min; fresh share UNKNOWN (no numeric ages; 27 rows with no value); router-station UNKNOWN; no usable poll for 13 min (450s bound): 81% last hour, 77% fresh (6 no value); note3 current 75s (180s bound): 97% last hour, 100% fresh, median 35 s")
    model["status"].append("latest bedroom camera attempt 3 min ago: image captured")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16, 02/04Z 18; quietest 03Z activity 0.003 (pooled median; 74% living room); bedroom camera 60% unavailable); window mean luma 37, activity 0.003")
    model["status"].append("audio livingroom: speech 19 min ago; listener row 0 s old; newest segment dropped at the energy gate")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    for name in ("redmi10", "router-station", "note3"):
        assert any(name in l for l in lines), (name, lines)
    assert any(l.startswith("audio livingroom: speech") for l in lines), lines
    assert any(l.startswith("night prior") for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines
    assert any("derived rows cut" in l for l in lines), lines


def test_frame_vantage_starts_outrank_audio_night_when_attempt_is_long():
    # Live 2026-12-16 00:53Z: budget 6, attempt block 3 rows (failing
    # upload with cause clauses), vantages 3 rows. room after attempt
    # was 3; expanded cap (room - audio - 1 night row) was 1, so only
    # redmi10 started above the cut and the current router/note3
    # vantages vanished whole behind the audio/night first rows.
    # Starts now expand past both reserves (bounded by room) when they
    # still exceed the expanded cap; audio/night fall to the named cut.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 62.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 UNKNOWN (60s bound): 36% last hour, 84% fresh (4 no value), median 31 s; router-station current 115s (450s bound): 93% last hour, 96% fresh (1 no value), median 2 min; note3 current 101s (180s bound): 96% last hour, 100% fresh, median 21 s")
    model["status"].append("latest bedroom camera attempt 3 min ago: UNKNOWN (Mac connection unavailable during source upload; no answer for 2 h; host listed on Wi-Fi 114 s ago, but it did not answer a network probe (asleep, off or off the network all fit); last usable image 2 h ago)")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.003 (pooled median; 74% living room); bedroom camera 59% unavailable; window mean luma 38, activity 0.004; darkest near-ties, 02/04Z 18")
    model["status"].append("audio livingroom: speech 21 min ago; listener row 6 s old; wake-word hints 42 in 7d, newest 3 h ago (not a person claim)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    for name in ("redmi10", "router-station", "note3"):
        assert any(name in l for l in lines), (name, lines)
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("derived rows cut" in l for l in lines), lines

def test_frame_long_attempt_shows_verdict_rows_and_keeps_audio():
    # Live 2026-12-16 01:06Z: budget 6; the failing-upload attempt wraps
    # to 3 rows whole and vantages starts (3) took the rest, so audio
    # and night fell whole and the pane said nothing about the listener.
    # The shown attempt is now capped at its verdict rows (through
    # `no answer for`, trimmed at the last clause boundary) and the
    # starts expansion is bounded by room-audio when the starts fit
    # there: all three vantages and the audio verdict survive; night
    # falls to the named cut. The full attempt stays in the saved twin.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 62.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 UNKNOWN (60s bound): 36% last hour, 84% fresh (4 no value), median 31 s; router-station current 115s (450s bound): 93% last hour, 96% fresh (1 no value), median 2 min; note3 current 101s (180s bound): 96% last hour, 100% fresh, median 21 s")
    model["status"].append("latest bedroom camera attempt 3 min ago: UNKNOWN (Mac connection unavailable during source upload; no answer for 2 h; host listed on Wi-Fi 114 s ago, but it did not answer a network probe (asleep, off or off the network all fit); last usable image 2 h ago)")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.003 (pooled median; 74% living room); bedroom camera 59% unavailable; window mean luma 38, activity 0.004; darkest near-ties, 02/04Z 18")
    model["status"].append("audio livingroom: speech 21 min ago; listener row 6 s old; wake-word hints 42 in 7d, newest 3 h ago (not a person claim)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    model["banner"].append("derived detail banner")
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    for name in ("redmi10", "router-station", "note3"):
        assert any(name in l for l in lines), (name, lines)
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("no answer for 2 h" in l for l in lines), lines
    assert not any("did not answer a network" in l for l in lines), lines
    assert any(l.startswith("audio livingroom: speech") for l in lines), lines
    assert not any(l.startswith("night prior") for l in lines), lines
    assert any("derived rows cut" in l for l in lines), lines
def test_fit_pane_negative_budget_keeps_wrapped_core_blocks_whole():
    # Live 2026-12-26 17:16Z: head 32 + legend 9 + note 1 exceeded PANE_ROWS
    # by one row, and the budget<0 fallback sliced core by row count: the
    # wrapped rssi-motion line ended `... 1605 buckets (239` and lost its
    # `active); RSSI 5 min old; 60m UNKNOWN pre-start` row. Whole wrapped
    # blocks are dropped from the head (first the one-row living activity
    # line) instead of splitting a line mid-clause.
    head = ["SENSES MAP  apartment, best guess (2026-12-26 17:16Z)"] \
        + ["tile row %d" % i for i in range(11)] \
        + ["+-- status " + "-" * 60]
    core = [
        "activity living  [..........] 34 min (stale); frame recent, bucket sparse (2 pairs, need 3)",
        "activity bedroom [..........] 2.1d (stale); bucket sparse (1 pair, need 3); camera host",
        "    unreachable",
        "camera frame 13 min old; newest usable frame: living-room 13 min, bedroom 77 min",
        "phone Redmi10 [..........] newest row 4.7d (status stale accel UNKNOWN); peer offline: off",
        "    tailnet or unreachable; spool lost 785606 rows (oldest-first; not the cause);",
        "    on Wi-Fi 5 GHz -32 dBm",
        "phone Note3 body app silent: Note3 body-app stream silent 4.8 days (light and RSSI); separate",
        "    adb sampler tried 3 min ago: UNKNOWN (adb: device not found)",
        "    found [phone attached on USB in MTP mode only; enable USB",
        "    debugging on the phone])",
        "rssi UNKNOWN, redmi10 stale: newest RSSI row is 4.7d old after the 29.8 s phone clock lag (stale",
        "    > 60 s); leave-one-out 0/3, majority 0.33",
        "rssi-motion router-station: NO_SIGNAL (gate: auc 0.589 < 0.60) (correlation only, not",
        "    occupancy); AUC std 0.589 level 0.505; day-shift p=0.040; hour p=0.040; 1605 buckets (239",
        "    active); RSSI 5 min old; 60m UNKNOWN pre-start",
        "map confidence LOW",
        "  rooms measured 0 of 2 (sizes are assumed); door UNKNOWN; people with a fresh label 0 of 3",
        "  raise LOW: measure one room's width+depth (labels/doors don't matter)",
    ]
    derived = [
        "rssi vantages: redmi10 UNKNOWN; router-station current; note3 UNKNOWN",
        "latest bedroom camera attempt 102 s ago: UNKNOWN (Mac connection unavailable)",
    ]
    tail = ["+-- legend " + "-" * 60] + ["legend row %d" % i for i in range(8)]
    out = head + core + derived + tail
    fitted = mt._fit_pane(out, out)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    assert all(len(l) <= mt.MAX_WIDTH for l in fitted), fitted
    joined = "\n".join(fitted)
    # The whole rssi-motion block survives, including the 60m companion state.
    assert "rssi-motion router-station: NO_SIGNAL" in joined, fitted
    assert "1605 buckets (239" in joined, fitted
    assert "active); RSSI 5 min old; 60m UNKNOWN pre-start" in joined, fitted
    # Whole wrapped blocks are dropped from the oldest core head to make room,
    # but the room-activity blocks are the primary camera reading: they are
    # reserved by shortening the longest kept block (Note3, whose 4-row block
    # drops to its clean 2-row prefix) rather than hidden while the frame line
    # says "newest usable frame".
    assert "activity living" in joined, fitted
    assert "activity bedroom" in joined, fitted
    assert "rssi vantages: redmi10 UNKNOWN; router-station current; note3 UNKNOWN" in joined, fitted
    assert "latest bedroom camera attempt 102 s ago: UNKNOWN" in joined, fitted
    assert any(l.startswith("map confidence") for l in fitted), fitted
    assert "+-- 3 more status rows cut to fit the pane" in fitted, fitted


def test_fit_pane_starved_budget_keeps_vantage_first_row():
    # Live 2026-12-25 05:19Z: head 29 + legend 9 + cut note leaves a
    # 2-row derived budget. The rendered derived order is vantages first,
    # then the failing-upload attempt; at 05:19Z the attempt block is 2
    # rows and greedy fill consumed both, so rssi vantages (sensor-validity
    # evidence, first derived line) showed zero rows. The attempt is capped
    # to one verdict row and vantage's first row survives above the cut;
    # the attempt tail falls to the named cut rather than being dropped
    # silently.
    head = ["SENSES MAP  apartment, best guess (2026-12-25 05:19Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(27)]
    tail = ["+-- legend " + "-" * 60] + ["legend %d" % i for i in range(8)]
    derived = [
        "rssi vantages: redmi10 UNKNOWN (60s bound): 36% last hour, 84% fresh,",
        "    router-station current 115s (450s bound): 93% last hour, 96% fresh,",
        "    note3 current 101s (180s bound): 96% last hour, 100% fresh, median 21 s",
        "latest bedroom camera attempt 3 min ago: UNKNOWN (Mac connection unavailable during source",
        "    upload; no answer for 10 h)",
        "night prior 21-05Z fits: darkest 03Z luma 16 (living-room)",
        "audio livingroom: speech 21 min ago; listener row 6 s old",
    ]
    out = head + derived + tail
    assert len(head) == 29 and len(tail) == 9
    fitted = mt._fit_pane(out, out)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    attempt = [l for l in fitted if l.startswith("latest bedroom camera attempt")]
    assert len(attempt) == 1, fitted
    vantage = [l for l in fitted if l.startswith("rssi vantages:")]
    assert len(vantage) == 1, fitted
    ai = fitted.index(attempt[0])
    vi = fitted.index(vantage[0])
    assert vi == ai + 1, (ai, vi, fitted)
    assert "no answer for 10 h" not in "\n".join(fitted), fitted
    assert any("derived rows cut" in l for l in fitted), fitted




def test_fit_pane_compact_vantages_keeps_every_vantage_at_two_row_budget():
    # Live 2026-12-25 22:41Z: head 29 + legend 9 + cut note leaves a 2-row
    # derived budget; the 1-row attempt block takes one and the vantages block
    # gets one row. Showing only the first vantage start named dead redmi10 and
    # silently dropped router-station (current) and note3, so the map read as
    # if all RSSI sight were dead. The compact row names every vantage verdict.
    head = ["SENSES MAP  apartment, best guess (2026-12-25 22:41Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(27)]
    tail = ["+-- legend " + "-" * 60] + ["legend %d" % i for i in range(8)]
    derived = [
        "rssi vantages: redmi10 UNKNOWN; no usable poll for 4.0d; fresh share UNKNOWN",
        "    (no numeric ages; 26 rows with no value); router-station current 3min (450s",
        "    bound): 96% last hour, 100% fresh at poll, median 2min; note3 UNKNOWN; no",
        "    usable poll for 4.0d; fresh share UNKNOWN (no numeric ages; 26 rows with no value)",
        "latest bedroom camera attempt 86 s ago: UNKNOWN",
        "night prior 21-05Z fits: darkest 03Z luma 16 (living-room)",
    ]
    out = head + derived + tail
    assert len(head) == 29 and len(tail) == 9
    fitted = mt._fit_pane(out, out)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    vantage = [l for l in fitted if l.startswith("rssi vantages:")]
    assert len(vantage) == 1, fitted
    row = vantage[0]
    assert "redmi10 UNKNOWN 4.0d" in row, row
    assert "router-station current 3min" in row, row
    assert "note3 UNKNOWN 4.0d" in row, row
    assert len(row) <= mt.MAX_WIDTH, row
    assert any(l.startswith("latest bedroom camera attempt") for l in fitted), fitted
    assert any("rows cut to fit the pane" in l for l in fitted), fitted


def test_fit_pane_negative_budget_keeps_all_vantages_in_compact_row():
    # Live 2026-12-26 18:08Z: head+legend overflows PANE_ROWS so the
    # budget<0 fallback runs (room=1 after no confidence block). The old code
    # kept only block[0] -- `redmi10 UNKNOWN ...` -- silently dropping
    # router-station current and note3, so the map read as if all RSSI sight
    # were dead. The compact row names every vantage verdict on that one row.
    head = ["SENSES MAP  apartment, best guess (2026-12-26 18:08Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(34)]
    tail = ["+-- legend " + "-" * 60] + ["legend row %d" % i for i in range(8)]
    derived = [
        "rssi vantages: redmi10 UNKNOWN; no usable poll for 4.8d; fresh share UNKNOWN",
        "    (no numeric ages; 26 rows with no value); router-station current 4min (450s",
        "    bound): 100% last hour, 100% fresh at poll, median 3min; note3 UNKNOWN; no",
        "    usable poll for 4.9d; fresh share UNKNOWN (no numeric ages; 26 rows with no value)",
        "latest bedroom camera attempt 2 min ago: UNKNOWN (Mac connection unavailable)",
    ]
    out = head + derived + tail
    fitted = mt._fit_pane(out, out)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    vantage = [l for l in fitted if l.startswith("rssi vantages:")]
    assert len(vantage) == 1, fitted
    row = vantage[0]
    assert "router-station current 4min" in row, row
    assert "note3 UNKNOWN 4.9d" in row, row
    assert len(row) <= mt.MAX_WIDTH, row


def test_vantages_line_fits_two_rows_at_live_numbers(tmp_path):
    # Live 2026-12-12 17:37Z: the frame leaves the derived block only 2 rows
    # (head 29 + legend 9 in a 41-row pane), the attempt line reserves 1, so
    # the vantages block must fit ONE more row per... no: 2 rows total, and
    # the 17:14Z fix only freed a row at fixture widths, so the live pane
    # still cut the router's "last hour" clause. The frame wraps status at
    # MAX_WIDTH - 4 with a 4-space continuation indent; this pins the live
    # numbers (7d median 7 h, 92% fresh, 143 polls without an age) to 2 rows.
    import textwrap
    t = NOW.timestamp()
    rows = []
    for k in range(40):                       # fresh polls, one vantage stale
        rows.append(_rssi_row(t - 300 - 7 * k, 30 + k, 150))
    rows.append(_rssi_row(t - 120, 7 * 86400, 5000))
    row = _rssi_row(t - 60, 30, 150)
    row["vantages"][1]["rssi_age_s"] = None   # a poll with no age is an attempt too
    rows.append(row)
    _write_rssi_history(tmp_path, rows)
    line = mt.vantage_freshness_clause(str(tmp_path), NOW)
    wrapped = textwrap.wrap(line, mt.MAX_WIDTH - 4, subsequent_indent="    ")
    assert len(wrapped) == 3, wrapped
    assert "note3" in wrapped[-1], wrapped


def test_derived_cut_note_names_every_section_without_clipping():
    # Live 13:28Z: the note read "... audio, outage" -- clipped at MAX_WIDTH,
    # so the reader never learned the end of the named list. The note must
    # fit whole, and with only generic derived rows cut it names the full
    # static list (fallback when no named section has unshown rows).
    model = _model(_state(FRESH_ILYA), phone={"age_s": 5.0, "status": "ok",
                                              "collector_t": NOW.timestamp() - 10})
    model["status"].append("rssi vantages: derived detail follows")
    for i in range(30):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    notes = [l for l in lines if "derived rows cut" in l]
    assert len(notes) == 1, lines
    assert notes[0].endswith("(night prior, priors, cameras, audio, phones, activity age)"), notes
    assert len(notes[0]) <= mt.MAX_WIDTH, notes


def test_derived_cut_note_omits_fully_shown_audio_section():
    # Live HEAD 01:54Z: the audio line is one wrapped row, shown whole by
    # the reserve, yet the static note named "audio" among the cut
    # sections -- a reader could not tell the listener verdict above was
    # complete. Fully shown sections drop out of the list; partly shown
    # sections (attempt/vantages tails cut) stay.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 62.4 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 UNKNOWN (60s bound): 36% last hour, 84% fresh (4 no value), median 31 s; router-station current 115s (450s bound): 93% last hour, 96% fresh (1 no value), median 2 min; note3 current 101s (180s bound): 96% last hour, 100% fresh, median 21 s")
    model["status"].append("latest bedroom camera attempt 3 min ago: UNKNOWN (Mac connection unavailable during source upload; no answer for 2 h; host listed on Wi-Fi 114 s ago, but it did not answer a network probe (asleep, off or off the network all fit); last usable image 2 h ago)")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.003 (pooled median; 74% living room); bedroom camera 59% unavailable; window mean luma 38, activity 0.004; darkest near-ties, 02/04Z 18")
    model["status"].append("audio livingroom UNKNOWN (no fresh listener row)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    model["banner"].append("derived detail banner")
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert any(l.startswith("audio livingroom UNKNOWN") for l in lines), lines
    notes = [l for l in lines if "derived rows cut" in l]
    assert len(notes) == 1, lines
    assert "audio" not in notes[0], notes
    assert "night prior" in notes[0], notes
    assert len(notes[0]) <= mt.MAX_WIDTH, notes


def test_derived_cut_note_fallback_omits_fully_shown_audio_section():
    # Live 2026-12-16 04:0xZ: the audio verdict was reserved whole and only
    # generic rows were cut, so no named section had unshown rows and the
    # fallback named the full static list -- audio included, contradicting
    # the line shown right above it. The fallback now names only sections
    # with no shown row (live: 18 derived rows cut; audio shown whole).
    model = _model(_state(FRESH_ILYA), phone={"age_s": 5.0, "status": "ok",
                                              "collector_t": NOW.timestamp() - 10})
    model["status"].append("rssi vantages: short line")
    model["status"].append("audio livingroom UNKNOWN (no fresh listener row)")
    for i in range(12):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert any(l.startswith("audio livingroom UNKNOWN") for l in lines), lines
    notes = [l for l in lines if "derived rows cut" in l]
    assert len(notes) == 1, lines
    assert "audio" not in notes[0], notes
    assert len(notes[0]) <= mt.MAX_WIDTH, notes


def test_derived_cut_note_counts_wrapped_rows_not_logical_lines():
    # Live 15:44Z: the note read "35 derived lines cut" while only 15 logical
    # derived lines existed (they wrap to 41 rows; 6 shown, 35 rows cut).
    # The count is wrapped rows; pin it arithmetically from the output:
    # N == total wrapped derived rows - derived rows shown above the note.
    import re, textwrap
    model = _model(_state(FRESH_ILYA), phone={"age_s": 5.0, "status": "ok",
                                              "collector_t": NOW.timestamp() - 10})
    model["status"].append("rssi vantages: derived detail follows")
    for i in range(30):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    start = next(i for i, s in enumerate(model["status"]) if s.startswith("rssi vantages"))
    total_rows = sum(len(textwrap.wrap(s, mt.MAX_WIDTH - 4, subsequent_indent="    ") or [""])
                     for s in model["status"][start:])
    lines = mt.frame(model, NOW, color=False).splitlines()
    note_at = next(i for i, l in enumerate(lines) if "derived rows cut" in l)
    shown_rows = note_at - next(i for i, l in enumerate(lines) if l.startswith("rssi vantages"))
    n = int(re.search(r"^\+-- (\d+) derived rows cut", lines[note_at]).group(1))
    assert n == total_rows - shown_rows, (n, total_rows, shown_rows, lines)
    assert not any("derived lines cut" in l for l in lines), lines

def test_frame_keeps_night_prior_verdict_above_the_cut():
    # Live 2026-12-13 00:06Z: budget 4 rows (attempt 1 + vantages 2 + note);
    # the night-prior line (2 wrapped rows) was cut whole, so the legend's
    # bedroom guess showed with none of the evidence that validates the
    # 21-05Z night window. Its first wrapped row (verdict + darkest hour)
    # is now reserved after vantages; the window-mean/scope tail falls to
    # the named cut. The vantages tail clause must still survive.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": ("rssi (Redmi10): UNKNOWN, redmi10 stale: newest RSSI row is "
        "249995.4 s old after the 23.7 s phone clock lag (stale > 60 s); "
        "leave-one-out 0/3, majority 0.33 (all 3 labels -60 dBm, no room spread)")}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    # Live-shaped vantages (2 wrapped rows; a longer stale clause wraps to
    # 3 and eats the whole budget before the night reserve runs).
    model["status"].append("rssi vantages: redmi10 stale 76.5h (60s bound): 0% last hour, 38% fresh, median 8 h; router-station current 234s (450s bound): 96% last hour, 92% fresh (148 no age), median 2 min")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16; quietest 03Z activity 0.002 (luma from the living room camera only); window mean luma 37, activity 0.003")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("night prior 21-05Z fits: darkest 03Z luma 16; quietest 03Z activity 0.002") for l in lines), lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any(l.startswith("rssi vantages:") for l in lines), lines
    assert any("96% last hour" in l for l in lines), lines
    assert any(l.startswith("map confidence") for l in lines), lines
    assert any("derived rows cut" in l for l in lines), lines


def test_frame_keeps_night_prior_exposure_row_above_the_cut():
    # Live 2026-12-13 04:54Z: the "(pooled median; 91% of rows living room)"
    # caveat wraps to the night-prior's SECOND row, but _fit_pane reserved
    # only the first, so the 97f00ccea fix was invisible in the 41-row pane
    # (budget 4: attempt 1 + vantages 2 + night 1). The activity-age
    # explainer is demoted to derived (budget 5) and the night reserve
    # takes 2 rows when the exposure clause is present; vantages tail and
    # attempt line must still survive.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": ("rssi (Redmi10): UNKNOWN, redmi10 stale: newest RSSI row is "
        "249995.4 s old after the 23.7 s phone clock lag (stale > 60 s); "
        "leave-one-out 0/3, majority 0.33 (all 3 labels -60 dBm, no room spread)")}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale 81.3h (60s bound): 0% last hour, 38% fresh, median 8 h; router-station current 234s (450s bound): 96% last hour, 92% fresh (148 no age), median 2 min")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room)); window mean luma 37, activity 0.003")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any("pooled median; 91% living room" in l for l in lines), lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("96% last hour" in l for l in lines), lines
    assert any("derived rows cut" in l and "activity age" in l for l in lines), lines

def test_frame_never_shows_a_headless_clause_label_at_the_cut():
    # Live 2026-12-15 22:10Z: the night reserve's two rows ended `... activity
    # 0.004; darkest` and the next row held `near-ties, 02/04Z 18`, so the
    # reader saw a label whose values were cut away while the exposure caveat
    # sat on the same row. A shown row must not end on a clause label, and the
    # pooled-median caveat (which the reserve exists for) must survive.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    model = mt.build_model(FLOOR, None, _state(FRESH_ILYA), None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale 81.3h (60s bound): 0% last hour, 38% fresh, median 8 h; router-station current 234s (450s bound): 96% last hour, 92% fresh (148 no age), median 2 min")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z fits: darkest 03Z luma 16 (living-room); "
                           "quietest 03Z activity 0.003 (pooled median; 74% living room); "
                           "bedroom camera 59% unavailable; window mean luma 38, activity 0.004; "
                           "darkest near-ties, 02/04Z 18")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    headless = tuple("; " + s for s in ("darkest", "quietest", "near-ties", "window mean luma"))
    assert not [l for l in lines if l.rstrip().endswith(headless)], lines
    # The caveat wraps across the two reserved rows ("... (pooled" ends row 1,
    # "median; 74% living room)" opens row 2); assert it survives whole, not on
    # one row.
    joined = "\n".join(lines)
    assert "(pooled" in joined and "median; 74% living room)" in joined, lines


def test_whole_clauses_trims_headless_median_and_hole():
    # Live HEAD frame 2026-12-16 04:49Z: the pane vantages rows ended
    # `...100% fresh, median` — the note3 median value was cut below the
    # pane. The vantage tail is `, median <v>` / `, hole <v> to <t>`, not
    # the `; <label>` shape DERIVED_LABELS covered, so the headless rule
    # missed it. A complete median/hole value is never trimmed.
    assert mt._whole_clauses(["    rows with no value); note3 current 61s: 100% fresh, median"]) == \
        ["    rows with no value); note3 current 61s: 100% fresh"]
    assert mt._whole_clauses(["router-station: 94% last hour, hole"]) == \
        ["router-station: 94% last hour"]
    assert mt._whole_clauses(["note3: 100% fresh, median 37s"]) == \
        ["note3: 100% fresh, median 37s"]
    assert mt._whole_clauses(["x; darkest"]) == ["x"]
    # Live pinned frame 2026-12-16 08:09Z: textwrap split between
    # `100% fresh,` and `median 2min`, so the last shown row ended on a bare
    # comma that no label rule matched. A trailing separator is never kept.
    assert mt._whole_clauses(["note3 current 3min: 96% last hour, 100% fresh,"]) == \
        ["note3 current 3min: 96% last hour, 100% fresh"]
    assert mt._whole_clauses(["router-station past 7min (450s bound): 72% last hour;"]) == \
        ["router-station past 7min (450s bound): 72% last hour"]
    assert mt._whole_clauses(["note3: 100% fresh, median 37s"]) == \
        ["note3: 100% fresh, median 37s"]


def test_whole_clauses_trims_open_parenthetical():
    # Live 2026-12-22 15:16Z: the note3 vantage clause ended mid-parenthetical,
    # `fresh share UNKNOWN (no`, showing a reader half a clause with no closing
    # value. Trim back to the opening paren and let the cut note account for
    # the dropped rows.
    assert mt._whole_clauses(["note3 UNKNOWN; no usable poll for 17 h; fresh share UNKNOWN (no"]) == \
        ["note3 UNKNOWN; no usable poll for 17 h; fresh share UNKNOWN"]
    # Balanced parens are left whole.
    assert mt._whole_clauses(["note3: 100% fresh (good), median 37s"]) == \
        ["note3: 100% fresh (good), median 37s"]
    # An unclosed paren after a trailing separator is trimmed there too.
    assert mt._whole_clauses(["fresh share UNKNOWN (no,"]) == \
        ["fresh share UNKNOWN"]

def test_night_reserve_keeps_the_share_whole_when_it_wraps_to_a_third_row():
    # Naming the camera lengthened the clause: at pane width the live shape
    # wraps `; bedroom camera 59%` onto row 2 and `unavailable)` onto row 3,
    # so a fixed two-row reserve showed the share half cut.
    block = ["night prior 21-05Z contains the darkest and quietest hour (living room",
             "    luma only; quietest 04Z activity 0.002 (pooled median; 91% living room);",
             "    bedroom camera 59% unavailable); window mean luma 37, activity 0.003"]
    assert mt._night_reserve_rows(block) == 3
    # The clause after the share wraps onto a fourth row; it is reserved too.
    assert mt._night_reserve_rows(block + ["    0.004"]) == 4
    # Without the share clause the pooled caveat still takes two rows.
    assert mt._night_reserve_rows(block[:2]) == 2
    # A plain verdict row is one.
    assert mt._night_reserve_rows(["night prior 21-05Z fits: darkest 03Z luma 16"]) == 1
    assert mt._night_reserve_rows([]) == 0


def test_frame_keeps_bedroom_unavailable_row_above_the_cut():
    # The bedroom-unavailable clause wraps to the night prior's second row;
    # without the reserve the pane showed the verdict and cut the supply fact
    # (live 2026-12-13: 59% of bedroom camera-night hours unavailable, named
    # only on the cut learned-prior line).
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": ("rssi (Redmi10): UNKNOWN, redmi10 stale: newest RSSI row is "
        "249995.4 s old after the 23.7 s phone clock lag (stale > 60 s); "
        "leave-one-out 0/3, majority 0.33 (all 3 labels -60 dBm, no room spread)")}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale 81.3h (60s bound): 0% last hour, 38% fresh, median 8 h; router-station current 234s (450s bound): 96% last hour, 92% fresh (148 no age), median 2 min")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room); bedroom camera 59% unavailable); window mean luma 37, activity 0.003")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    # The share wraps across the night block's rows at pane width (`bedroom
    # camera 59%` on row 2, `unavailable)` on row 3), so read the block joined:
    # the clause must be complete, not cut after the percentage.
    at = next(i for i, l in enumerate(lines) if l.startswith("night prior"))
    block = [lines[at]]
    for l in lines[at + 1:]:
        if not l.startswith("    "):
            break
        block.append(l)
    assert "bedroom camera 59% unavailable" in " ".join(x.strip() for x in block), block
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("96% last hour" in l for l in lines), lines
    assert not any(l.startswith("activity age = ") for l in lines), lines


def test_frame_keeps_day_prior_clustered_rows_when_room_remains():
    # Live 2026-12-14 20:44Z: the learned-day-prior line wraps to 4 rows
    # with both clustered caveats on rows 3-4, and _fit_pane spent the
    # whole budget on attempt + vantages + night-prior, cutting the line
    # whole while the cut note named "priors". When room remains after
    # the validity reserves, keep row 0 (verdict) plus the caveat rows
    # from the first "clustered by date" row; validity rows still win.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": "rssi UNKNOWN"}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale 81.3h; router-station current 234s")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room); bedroom camera 59% unavailable); window mean luma 37, activity 0.003")
    d = ("learned day prior (living room): adopted; 12 drive a guess, "
         "but the margin is not significant once night hours are clustered by date (t -1.62)")
    model["status"].append(d)
    model["status"].append("activity age = newest usable 15-min bucket; bar is bucket age, not camera health")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any("hours are clustered by date (t -1.62)" in l for l in lines), lines
    assert any(l.startswith("learned day prior (living room): adopted") for l in lines), lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("router-station current 234s" in l for l in lines), lines
    assert any("pooled median; 91% living room" in l for l in lines), lines


def test_frame_day_prior_without_clustered_caveat_is_not_reserved():
    # No clustered clause: no reserve is taken for the day-prior line, so
    # it stays in list order and the validity rows above still win. Same
    # live shape as the clustered test, with the caveat clauses removed.
    phone = {"age_s": 227000.0, "status": "stale", "collector_t": NOW.timestamp() - 10,
             "peer_delivery": {"state": "verified", "verdict": "peer-absent",
             "peer_online": False, "delivery_age_seconds": 500,
             "spool_overflow": {"dropped_rows": 777032,
             "collected_epoch_s": 1796826942}},
             "note3_body_app": {"status": "silent", "app_state_unknown": True,
             "reason": "Note3 body-app stream silent 59.7 days (light and RSSI)"},
             "note3_sample_age_s": 46.0}
    state = _state(FRESH_ILYA)
    state["rssi"] = {"text": ("rssi (Redmi10): UNKNOWN, redmi10 stale: newest RSSI row is "
        "249995.4 s old after the 23.7 s phone clock lag (stale > 60 s); "
        "leave-one-out 0/3, majority 0.33 (all 3 labels -60 dBm, no room spread)")}
    model = mt.build_model(FLOOR, None, state, None, phone, NOW,
                           stability=(8, 1115, 2857))
    model["status"].append("rssi vantages: redmi10 stale 81.3h (60s bound): 0% last hour, 38% fresh, median 8 h; router-station current 234s (450s bound): 96% last hour, 92% fresh (148 no age), median 2 min")
    model["status"].append("latest bedroom camera attempt 37 s ago: frame marked blind; last usable image 3 h ago")
    model["status"].append("night prior 21-05Z contains the darkest and quietest hour (living room luma only; 03Z luma 16; quietest 04Z activity 0.002 (pooled median; 91% living room); bedroom camera 59% unavailable); window mean luma 37, activity 0.003")
    model["status"].append("learned day prior (living room): adopted; 15 hours usable, 12 drive a guess (living room by day, competing with the night prior 21-05Z; held-out 593h/38d)")
    for i in range(10):
        model["status"].append("derived detail %d %s" % (i, "word " * 20))
    lines = mt.frame(model, NOW, color=False).splitlines()
    assert len(lines) <= mt.PANE_ROWS, lines
    assert any(l.startswith("latest bedroom camera attempt") for l in lines), lines
    assert any("96% last hour" in l for l in lines), lines
    assert any("pooled median; 91% living room" in l for l in lines), lines


def test_fit_pane_trims_attempt_to_fund_night_verdict_row():
    # Live 2026-12-16 18:13Z, pin 79e71270c (contains 9e2fd6000): head 24 +
    # legend 9 + note in a 41-row pane leaves budget 7. With the failing
    # attempt block at 3 rows the 3-row vantages block took the rest, the
    # 9e2fd6000 whole-block reserve priced itself out and the night prior
    # vanished whole (`38 derived rows cut ... (night prior, ...)`). The
    # attempt trim now prices the night first-row floor, so a 3-row attempt
    # trims to 2 verdict rows and the night verdict row survives whole.
    head = ["SENSES MAP  apartment, best guess (2026-12-16 18:13Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(22)]
    tail = ["+-- legend " + "-" * 60] + ["legend %d" % i for i in range(8)]
    derived = [
        "rssi vantages: redmi10 UNAVAILABLE; no usable poll for 18 min (60s bound): 16% last hour, 50%",
        "    fresh (10 no value); router-station UNKNOWN; no usable poll for 11 min (450s bound): 64%",
        "    last hour, 85% fresh (3 no value); note3 current 2min (180s bound): 68% last hour, 90% fresh",
        "    (2 no value), hole 17 min to 17:39Z",
        "latest bedroom camera attempt 103 s ago: UNKNOWN (Mac connection unavailable during source",
        "    upload; host listed on Wi-Fi 3 s ago, but it did not answer a network probe (asleep, off or",
        "    off the network all fit); last usable image 28 min ago)",
        "night prior 21-05Z fits: darkest 03Z luma 16 (living-room); quietest 03Z activity 0.003 (pooled",
        "    median; 75% living room); bedroom camera 60% unavailable; window mean luma 38, activity",
        "    0.004; darkest near-ties, 04Z 18",
        "audio livingroom: speech 17 min ago; listener row 0 s old; unheard 84 min of the last 24 h;",
        "    newest segment dropped at the energy gate; last analysed 2 min ago; dropped rows here median",
        "    RMS 238 (gate 300); wake-word hints 58 in 7d, newest 35 min ago (not a person claim)",
    ]
    out = head + derived + tail
    assert len(head) == 24 and len(tail) == 9
    fitted = mt._fit_pane(out, out)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    night = [l for l in fitted if l.startswith("night prior")]
    assert len(night) == 1, fitted
    assert night[0].endswith("quietest 03Z activity 0.003"), night
    assert "(pooled" not in night[0], night
    attempt = [l for l in fitted if l.startswith("latest bedroom camera attempt")]
    assert len(attempt) == 1, fitted
    ai = fitted.index(attempt[0])
    assert fitted[ai + 1].strip() == "upload)", fitted
    joined = "\n".join(fitted)
    for name in ("redmi10", "router-station", "note3"):
        assert name in joined, (name, fitted)
    assert any("unheard 84 min of the last 24 h" in l for l in fitted), fitted
    assert any("derived rows cut" in l and "night prior" in l for l in fitted), fitted


def test_fit_pane_does_not_name_fully_rewritten_audio_row_as_cut():
    # A wrapped audio block is joined into one reserved verdict row. When all
    # clauses fit that row, the cut note must not claim the audio was omitted.
    head = ["SENSES MAP  apartment, best guess (2026-12-18 23:00Z)",
            "+-- status " + "-" * 60] + ["core %d" % i for i in range(22)]
    tail = ["+-- legend " + "-" * 60] + ["legend %d" % i for i in range(8)]
    audio = ["audio livingroom: NO_SPEECH; row 0s;",
             "    unheard 84m/24h; dropped gate;",
             "    analysed 2m; hints 58/7d"]
    derived = (["rssi vantages: redmi10 stale; router-station current 234s"] + audio
               + ["phone outages: test detail %d" % i for i in range(10)])
    fitted = mt._fit_pane(head + derived + tail, head + derived + tail)
    assert len(fitted) <= mt.PANE_ROWS, fitted
    audio_row = next(line for line in fitted if line.startswith("audio livingroom"))
    assert "hints 58/7d" in audio_row, fitted
    cut_note = next(line for line in fitted if "derived rows cut" in line)
    assert "audio" not in cut_note, fitted


def _write_rssi_motion_reports(site, generated, rssi_age, companion_reason=None,
                               cstart="2026-12-27T00:00:00Z"):
    d = site / "senses/map"
    d.mkdir(parents=True, exist_ok=True)
    report = {
        "generated_utc": generated,
        "vantage": "router-station",
        "newest_rssi_age_s": rssi_age,
        "state": "NO_SIGNAL",
        "house": {
            "joined": 1630, "active": 240,
            "auc": {"rssi_std": 0.583, "level_dev": 0.504},
            "p_shift_null": {"rssi_std": 0.04},
            "stratified_by_hour": {"p_shift_null": {"rssi_std": 0.04}},
        },
    }
    (d / "rssi-motion-router-station.json").write_text(json.dumps(report))
    if companion_reason is not None:
        comp = {"state": "UNKNOWN", "protocol_start_utc": cstart,
                "reason": companion_reason}
        (d / "rssi-motion-router-station-60m.json").write_text(json.dumps(comp))


def test_rssi_motion_status_line_ages_input_from_now_not_report_time(tmp_path):
    # Live 2026-12-27 00:35Z: the hourly report was written 00:01Z with a 175 s input, and the
    # 60m companion's protocol had started at 00:00Z, yet the pane said "RSSI 2 min old; 60m
    # UNKNOWN pre-start". The row was 36 min old and the companion was post-start with no
    # usable camera coarse buckets.
    _write_rssi_motion_reports(tmp_path, "2026-12-27T00:01:37Z", 175,
                               companion_reason="no usable camera coarse buckets since protocol start")
    line = mt.rssi_motion_status_line(
        str(tmp_path), datetime.datetime(2026, 12, 27, 0, 35, tzinfo=UTC))
    assert "RSSI 36 min old" in line, line
    assert "60m UNKNOWN (no usable camera coarse buckets yet)" in line, line
    assert "pre-start" not in line, line


def test_rssi_motion_status_line_carries_60m_reason_and_progress(tmp_path):
    # Live 2027-01-02 07:01Z companion: reason under house, not top level, with counts.
    _write_rssi_motion_reports(tmp_path, "2027-01-02T07:01:29Z", 288)
    comp = {"state": "UNKNOWN", "protocol_start_utc": "2026-12-27T00:00:00Z",
            "house": {"state": "UNKNOWN", "joined": 49, "active": 8,
                      "reason": "need >= 300 joined buckets and >= 20 active"}}
    (tmp_path / "senses/map/rssi-motion-router-station-60m.json").write_text(json.dumps(comp))
    line = mt.rssi_motion_status_line(
        str(tmp_path), datetime.datetime(2027, 1, 2, 7, 29, tzinfo=UTC))
    assert "60m UNKNOWN need >= 300 joined buckets and >= 20 active (49 joined, 8 active so far)" in line, line
    # Malformed counts add only the reason, never a guessed number.
    comp["house"]["joined"] = "many"
    (tmp_path / "senses/map/rssi-motion-router-station-60m.json").write_text(json.dumps(comp))
    line = mt.rssi_motion_status_line(
        str(tmp_path), datetime.datetime(2027, 1, 2, 7, 29, tzinfo=UTC))
    assert "60m UNKNOWN need >= 300 joined buckets and >= 20 active" in line
    assert "active so far" not in line, line


def test_rssi_motion_status_line_labels_pre_start_and_gates_combined_age(tmp_path):
    _write_rssi_motion_reports(tmp_path, "2026-12-26T23:50:00Z", 30,
                               companion_reason="no usable camera coarse buckets since protocol start")
    before = mt.rssi_motion_status_line(
        str(tmp_path), datetime.datetime(2026, 12, 26, 23, 55, tzinfo=UTC))
    assert "RSSI 5 min old" in before and "60m UNKNOWN pre-start" in before, before
    # A report under the 2 h bound with a 4.5 h input passed the old check on the input's age
    # at generation; 2 h later the newest row is 6.5 h old and the pane must say UNKNOWN.
    _write_rssi_motion_reports(tmp_path, "2026-12-27T00:00:00Z", 4.5 * 3600,
                               companion_reason="stale router log")
    late = mt.rssi_motion_status_line(
        str(tmp_path), datetime.datetime(2026, 12, 27, 2, 0, tzinfo=UTC))
    assert "UNKNOWN (report/newest RSSI stale" in late, late

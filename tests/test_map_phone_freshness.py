"""The map's two Redmi10 freshness numbers are one source, not two literals.

``map_render.phone_home`` decides whether the phone is *home* (120 s, the reader's
per-row gate), while ``map_tiles`` draws the freshness bar against 900 s (the
household_phones stale label). The two limits are deliberately different, but the
120 s value was a private literal in ``map_render`` and the mirror-drift risk is
that one copy moves and the other silently keeps the old number. This test pins
both to the single reader constant so a drift fails here instead of on the map.
"""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_map_phone_freshness_matches_the_reader_gate():
    from mishe_tauftauf.redmi10_stream import MAX_ROW_AGE_S

    mr = _load("map_render", ROOT / "tools/map_render.py")
    assert mr.PHONE_MAX_AGE_S == MAX_ROW_AGE_S


def test_map_tiles_bar_scale_stays_the_household_phones_limit():
    mt = _load("map_tiles", ROOT / "tools/map_tiles.py")
    assert mt.PHONE_FRESH_S == 900

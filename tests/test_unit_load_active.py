"""Detector: a unit systemd refuses to start must not read as healthy.

The masked-keeper case (2026-12-16): ``android-body-usb`` was masked on disk,
so it vanished from ``list-units`` and stopped the Note3 stream for weeks
while a list-only check read GREEN. And the generation case (2026-10-16): a
broken fragment loads ``bad-setting`` while the old process still reads
``active (running)``. Both lanes must be read; either alone lies.
"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "unit_load_active", ROOT / "checks/unit-load-active.py")
ula = importlib.util.module_from_spec(spec)
sys.modules["unit_load_active"] = ula
spec.loader.exec_module(ula)

WATCHED = ("android-body-usb.service", "mishe-note3-sampler.service")

UNITS_OK = (
    "android-body-usb.service loaded active running USB keeper\n"
    "android-body-perception.service loaded active running Perception\n"
    "mishe-note3-sampler.service loaded active running Sampler\n"
)
FILES_OK = (
    "android-body-usb.service enabled enabled\n"
    "android-body-perception.service enabled enabled\n"
    "mishe-note3-sampler.service enabled enabled\n"
)


def test_clean_dump_is_green():
    code, line = ula.classify(UNITS_OK, FILES_OK, WATCHED)
    assert code == 0 and line.startswith("GREEN")


def test_a_bad_setting_fragment_is_red_even_while_active():
    code, line = ula.classify(
        UNITS_OK.replace("loaded active running", "bad-setting active running"),
        FILES_OK, WATCHED)
    assert code == 2 and "bad-setting" in line


def test_a_failed_oneshot_is_not_this_detectors_red():
    # failed-state verdicts belong to failed-unit-residue; a oneshot between
    # runs (and one deliberately left failed) must not double-RED here.
    code, line = ula.classify(
        UNITS_OK.replace("android-body-usb.service loaded active running",
                         "android-body-usb.service loaded failed failed"),
        FILES_OK, WATCHED)
    assert code == 0


def test_a_masked_watched_unit_is_red():
    code, line = ula.classify(
        UNITS_OK.replace("android-body-usb.service loaded active running\n", ""),
        FILES_OK.replace("android-body-usb.service enabled",
                         "android-body-usb.service masked"),
        WATCHED)
    assert code == 2 and "android-body-usb.service masked" in line


def test_a_missing_watched_unit_is_red_not_dropped():
    code, line = ula.classify(
        UNITS_OK, FILES_OK.replace(
            "mishe-note3-sampler.service enabled enabled\n", ""), WATCHED)
    assert code == 2 and "mishe-note3-sampler.service missing" in line


def test_a_disabled_watched_unit_is_red_at_boot():
    code, line = ula.classify(
        UNITS_OK, FILES_OK.replace(
            "android-body-usb.service enabled enabled",
            "android-body-usb.service disabled enabled"), WATCHED)
    assert code == 2 and "disabled" in line


def test_an_unstartable_unwatched_unit_does_not_red():
    # only the watched delivery chain is judged by unit-file state; a sibling
    # plant's masked housekeeping unit is not this site's stopped stream.
    code, _line = ula.classify(
        UNITS_OK + "android-body-docs.service loaded inactive dead Docs\n",
        FILES_OK + "android-body-docs.service masked enabled\n", WATCHED)
    assert code == 0


def test_an_empty_dump_is_unknown_never_green():
    assert ula.classify("", FILES_OK, WATCHED)[0] == 3
    assert ula.classify(UNITS_OK, "", WATCHED)[0] == 3


def test_unreadable_systemctl_is_unknown():
    def boom(_args):
        raise OSError("no systemctl")
    assert ula.sample(boom, WATCHED)[0] == 3


def test_the_duty_is_declared_with_bounded_timing():
    manifest = json.loads((ROOT / "duties.json").read_text())
    item = next(d for d in manifest["duties"] if d["name"] == "unit-load-active")
    assert item["resolver"] == "health"
    assert item["command"][1] == "{repo}/checks/unit-load-active.py"
    assert item["every"] == 300 and item["max_age"] >= item["every"] + item["timeout"]
    assert item["max_age"] <= 6 * item["every"]
    assert item.get("red_codes") == [2] and item.get("unknown_codes") == [3]
    # the failure it names must be stated against the silence it hid
    assert "masked" in item["covers"] and "Note3 body-app stream" in item["covers"]

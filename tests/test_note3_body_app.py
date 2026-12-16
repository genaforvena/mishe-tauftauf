"""Detector: the Note3 body app's own perception stream stopped, unseen by household-phones."""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("note3_body_app", ROOT / "checks/note3-body-app.py")
nb = importlib.util.module_from_spec(spec)
sys.modules["note3_body_app"] = nb
spec.loader.exec_module(nb)

NOW = 1_700_000_000.0


def _boundary(tmp_path, node="note3", light=None, rssi=None, nodes=None,
              delivery=None, node_state=None, cursor=None):
    if nodes is None:
        entry = {"node": node,
                 "light": {} if light is None else {"consumer_receipt_epoch_s": light},
                 "wifi_link_rssi": {} if rssi is None else {"consumer_receipt_epoch_s": rssi}}
        if cursor is not None:
            entry["cursor"] = cursor
        if delivery is not None:
            entry["channel_delivery"] = delivery
        if node_state is not None:
            entry["node_state"] = node_state
        nodes = [entry]
    path = tmp_path / "space.json"
    path.write_text(json.dumps({"nodes": nodes}), encoding="utf-8")
    return path


def test_a_fresh_receipt_is_green(tmp_path):
    code, lines = nb.evaluate(_boundary(tmp_path, light=NOW - 30, rssi=NOW - 45), NOW)
    assert (code, lines[0].split(":")[0]) == (0, "GREEN")


def test_a_stopped_stream_is_red_not_silent(tmp_path):
    # the real failure: the light receipt froze on 2026-10-14 while the adb sampler stayed fresh
    path = _boundary(tmp_path, light=NOW - 47.6 * 86400, rssi=NOW - 47.6 * 86400 + 1)
    code, lines = nb.evaluate(path, NOW)
    assert code == 2 and "RED:" in lines[0]
    assert "47.6 days old" in lines[0] and "adb sampler row is a different path" in lines[0]


def test_one_channel_missing_with_the_other_fresh_is_unknown_never_green(tmp_path):
    # the reviewed defect (release 9c308c356): a fresh light receipt must not hide a missing rssi channel
    code, lines = nb.evaluate(_boundary(tmp_path, light=NOW - 30), NOW)
    assert code == 3
    assert any("UNKNOWN" in line and "wifi_link_rssi" in line for line in lines)
    assert not any(line.startswith("GREEN") for line in lines)


def test_one_channel_missing_with_the_other_stale_stays_red(tmp_path):
    code, lines = nb.evaluate(_boundary(tmp_path, light=NOW - 3 * 86400), NOW)
    assert code == 2 and lines[0].startswith("RED:")
    assert any("UNKNOWN" in line and "wifi_link_rssi" in line for line in lines[1:])


def test_a_receipt_standing_exactly_at_the_bound_is_green(tmp_path):
    path = _boundary(tmp_path, light=NOW - 3600, rssi=NOW - 3600)
    assert nb.evaluate(path, NOW)[0] == 0


def test_one_channel_delivering_is_not_enough_for_the_worst_age(tmp_path):
    # the app's channels go silent together; one live channel cannot mask the frozen one
    path = _boundary(tmp_path, light=NOW - 10, rssi=NOW - 3 * 86400)
    assert nb.evaluate(path, NOW)[0] == 2


def test_a_missing_boundary_is_unknown_never_green(tmp_path):
    # a fresh site whose body app has never been read: no file, no GREEN
    path = tmp_path / "body" / "space.json"
    code, lines = nb.evaluate(path, NOW)
    assert code == 3 and "does not exist" in lines[0] and str(path) in lines[0]


def test_an_unreadable_boundary_is_unknown(tmp_path):
    path = tmp_path / "space.json"
    path.write_text("{not json", encoding="utf-8")
    code, lines = nb.evaluate(path, NOW)
    assert code == 3 and "unreadable" in lines[0]


def test_no_note3_node_is_unknown(tmp_path):
    path = _boundary(tmp_path, nodes=[{"node": "redmi10"}])
    assert nb.evaluate(path, NOW)[0] == 3


def test_a_node_with_no_receipt_is_unknown_never_zero(tmp_path):
    path = _boundary(tmp_path)
    code, lines = nb.evaluate(path, NOW)
    assert code == 3 and "never delivered a receipt" in lines[0]


def test_a_non_numeric_receipt_is_unknown(tmp_path):
    path = _boundary(tmp_path, light=True, rssi="stale")   # bool and str are not epochs
    assert nb.evaluate(path, NOW)[0] == 3


def test_a_future_dated_receipt_is_not_red(tmp_path):
    # a phone clock ahead of the host must not read as a stopped stream
    path = _boundary(tmp_path, light=NOW + 600, rssi=NOW - 5)
    assert nb.evaluate(path, NOW)[0] == 0


def test_main_writes_the_state_file_and_returns_red(tmp_path):
    home = tmp_path / "site"
    (home / "body").mkdir(parents=True)
    (home / "body" / "space.json").write_text(json.dumps({"nodes": [
        {"node": "note3",
         "light": {"consumer_receipt_epoch_s": NOW - 2 * 86400},
         "wifi_link_rssi": {"consumer_receipt_epoch_s": NOW - 2 * 86400}}]}), encoding="utf-8")
    state = home / "health" / "note3-body-app.json"
    assert nb.main(["--home", str(home), "--state", str(state)]) == 2
    stored = json.loads(state.read_text())
    assert stored["state"] == "RED" and stored["boundary"].endswith("body/space.json")
    assert not state.with_suffix(".json.tmp").exists()   # written through a rename, not in place


def test_a_frozen_cursor_is_named_without_claiming_the_app_is_dead(tmp_path):
    # the real case (found 2026-12-07): the cursor froze while the app was alive in a
    # collect-only session that sends no HTTP by design, so a frozen sequence must be
    # named as ambiguous, not as proof that the app stopped sending samples
    path = _boundary(tmp_path, light=NOW - 47.6 * 86400, rssi=NOW - 47.6 * 86400,
                     cursor=265956,
                     delivery={"reason": "cursor-freeze", "cursor_age_seconds": 46.1 * 86400})
    code, lines = nb.evaluate(path, NOW)
    assert code == 2
    assert "cursor froze at 265956" in lines[0] and "46.1 days ago" in lines[0]
    assert "collect-only" in lines[0]
    assert "stopped sending" not in lines[0]


def test_a_stale_node_state_is_unknown_not_off_in_the_red_reason(tmp_path):
    # the durable-state record is 32 days old here: the verdict must not claim OFF
    path = _boundary(tmp_path, light=NOW - 47.6 * 86400, rssi=NOW - 47.6 * 86400,
                     node_state={"mode": "UNKNOWN", "status": "stale",
                                 "reason": "node-state-stale",
                                 "observed_at_epoch_s": NOW - 32 * 86400})
    code, lines = nb.evaluate(path, NOW)
    assert code == 2
    assert "durable-state record is stale" in lines[0]
    assert "UNKNOWN, not OFF" in lines[0]
    assert "ON_COLLECT_ONLY" not in lines[0] and "app is OFF" not in lines[0]


def test_a_fresh_collect_only_observation_is_named(tmp_path):
    # a fresh record that says the app is deliberately not delivering HTTP
    path = _boundary(tmp_path, light=NOW - 47.6 * 86400, rssi=NOW - 47.6 * 86400,
                     node_state={"mode": "ON_COLLECT_ONLY", "status": "fresh",
                                 "observed_at_epoch_s": NOW - 600})
    code, lines = nb.evaluate(path, NOW)
    assert code == 2
    assert "ON_COLLECT_ONLY" in lines[0]
    assert "stale" not in lines[0]


def test_no_delivery_block_still_ages_the_stream(tmp_path):
    # a boundary with only receipts must not depend on the new blocks to be RED
    path = _boundary(tmp_path, light=NOW - 2 * 86400, rssi=NOW - 2 * 86400)
    code, lines = nb.evaluate(path, NOW)
    assert code == 2 and "2.0 days old" in lines[0]



class _FakeRun:
    """A systemctl stand-in: canned list-unit-files output, or failure."""

    def __init__(self, output=None, fail=False):
        self.output, self.fail = output, fail

    def __call__(self, _args):
        if self.fail:
            raise OSError("no systemctl")

        class R:
            returncode = 0
            stdout = self.output or ""
        return R()


def test_a_red_line_names_a_masked_keeper(tmp_path):
    # the real case (2026-12-16): android-body-usb masked since 2026-12-10
    # stopped the stream; the RED must name the unstartable keeper so a
    # resolver need not join the facts by hand.
    path = _boundary(tmp_path, light=NOW - 2 * 86400, rssi=NOW - 2 * 86400)
    run = _FakeRun(
        "android-body-usb.service masked enabled\n"
        "android-body-rendezvous.service enabled enabled\n"
        "android-body-perception.service enabled enabled\n"
        "mishe-note3-sampler.service enabled enabled\n")
    code, lines = nb.evaluate(path, NOW, run=run)
    assert code == 2
    assert "android-body-usb.service=masked UNSTARTABLE" in lines[0]


def test_a_red_line_names_an_unobserved_delivery_chain(tmp_path):
    # an unreadable systemctl must be named, never silently skipped -
    # a vanished diagnosis would read as a healthy chain.
    path = _boundary(tmp_path, light=NOW - 2 * 86400, rssi=NOW - 2 * 86400)
    code, lines = nb.evaluate(path, NOW, run=_FakeRun(fail=True))
    assert code == 2 and "delivery chain unobserved" in lines[0]


def test_a_green_line_does_not_read_the_delivery_chain(tmp_path):
    # the diagnosis qualifies a RED only; a fresh stream must not pay a
    # systemctl read (or inherit its failure) on the healthy path.
    def boom(_args):
        raise AssertionError("systemctl must not be read on GREEN")
    path = _boundary(tmp_path, light=NOW - 30, rssi=NOW - 30)
    code, _lines = nb.evaluate(path, NOW, run=boom)
    assert code == 0

def test_the_duty_is_declared_with_bounded_timing():
    manifest = json.loads((ROOT / "duties.json").read_text())
    item = next(d for d in manifest["duties"] if d["name"] == "note3-body-app")
    assert item["resolver"] == "senses"
    assert item["command"][1] == "{repo}/checks/note3-body-app.py"
    assert ["--home", "{home}"] == item["command"][2:4]
    assert item["every"] == 300 and item["max_age"] >= item["every"] + item["timeout"]
    assert item["max_age"] <= 6 * item["every"]
    assert item.get("red_codes") == [2] and item.get("unknown_codes") == [3]
    # the failure it names must be stated against the duty that cannot see it
    assert "household-phones" in item["covers"]
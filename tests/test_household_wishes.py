"""Wishes from room talk get a recorded fate, and a quiet conversation is handed over to harvest."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_household_call_watcher import NOW, _load, _site, cw, tau

wishes = _load("household_wishes")


def test_every_wish_has_a_fate_and_a_reason_and_renders_a_view(tmp_path):
    one = wishes.add(tmp_path, "свой dns сервер", "parked", "until the vpn fails again")
    wishes.add(tmp_path, "mishe switches note3 on", "doing", "senses, by 01-05")
    wishes.set_fate(tmp_path, one, "declined", "router is not ours to change")
    view = (tmp_path / wishes.VIEW).read_text(encoding="utf-8")
    assert "свой dns сервер — declined: router is not ours to change" in view
    assert "mishe switches note3 on — doing: senses, by 01-05" in view


def test_a_fate_without_a_reason_is_refused(tmp_path):
    try:
        wishes.add(tmp_path, "music", "parked", " ")
    except ValueError:
        return
    raise AssertionError("a parked wish needs what it waits for")


def test_report_tells_both_owners_each_fate_once(tmp_path):
    wishes.add(tmp_path, "record the music", "doing", "grinds to telegram")
    sent = []
    send = lambda who, text: sent.append((who, text)) or True
    assert wishes.report(tmp_path, send) == 1
    assert [who for who, _ in sent] == ["mesh-tg", "mesh-tg-roz"]
    assert "record the music — doing / делаю" in sent[1][1]
    assert wishes.report(tmp_path, send) == 0
    assert len(sent) == 2


def test_a_failed_send_is_retried_for_that_owner_only(tmp_path):
    wishes.add(tmp_path, "record the music", "doing", "grinds to telegram")
    assert wishes.report(tmp_path, lambda who, text: who == "mesh-tg") == -1
    sent = []
    assert wishes.report(tmp_path, lambda who, text: sent.append(who) or True) == 1
    assert sent == ["mesh-tg-roz"]


def test_a_quiet_conversation_is_handed_to_the_speaker_once(tmp_path, monkeypatch):
    site, calls, _ = _site(tmp_path, monkeypatch)
    cw.once(site, now=NOW - 60)
    assert tau.accept(site, NOW - 5, "миша, хочу свой днс сервер", "") == "stored"
    cw.once(site, now=NOW)
    cw.once(site, now=NOW + cw.TALK_QUIET_S - 60)
    assert len(calls) == 1  # only the call itself so far
    cw.once(site, now=NOW + cw.TALK_QUIET_S)
    assert len(calls) == 2
    message = calls[1][1]["input"]
    assert message.startswith("[dm] to=speaker\n")
    assert "Harvest" in message and "хочу свой днс сервер" in message
    cw.once(site, now=NOW + cw.TALK_QUIET_S + 60)
    assert len(calls) == 2


def test_the_call_router_sees_where_wishes_stand(tmp_path):
    wishes.add(tmp_path, "свой dns сервер", "parked", "until the vpn fails")
    assert "свой dns сервер — parked" in cw.hi.build_prompt(tmp_path, NOW, [], NOW)

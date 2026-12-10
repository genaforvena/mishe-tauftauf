"""Pure core of mishe_tauftauf.text_around_us: gates, storage, suspension, digest, split, retention.

No audio, no model, no network. Temporary site homes only. A fake transcriber stands in for whisper.
"""
import json
import os
import stat

import pytest

from mishe_tauftauf import text_around_us as tau

NOW = 1_796_863_200.0  # a fixed instant inside 2026-12-10 UTC
DAY = tau.day_of(NOW)


@pytest.fixture
def site(tmp_path):
    return tmp_path


def test_stop_phrase_suspends_and_stores_nothing(site):
    assert tau.accept(site, NOW, "ну всё, стоп", "") == "stop"
    assert tau.suspend_state(site, NOW + 1) == "stop phrase"
    assert tau.accept(site, NOW + 2, "привет", "") == "suspended"
    assert not tau._day_path(site, DAY).exists()


def test_stop_expires_after_an_hour(site):
    tau.accept(site, NOW, "хватит слушать", "")
    assert tau.suspend_state(site, NOW + 3601) is None


def test_quiet_file_suspends_at_once(site):
    (site / "quiet").write_text("")
    assert tau.accept(site, NOW, "добрый день", "") == "suspended"


def test_guests_is_a_stop_word_on_whole_words_only(site):
    assert tau.accept(site, NOW, "guests are here", "") == "stop"
    other = site / "other"
    other.mkdir()
    assert tau.accept(other, NOW + 100, "guestlist", "") == "stored"


def test_hallucinations_are_dropped(site):
    for text in ["Продолжение следует...", "Thanks for watching", "[BLANK_AUDIO]", "   "]:
        assert tau.accept(site, NOW, text, "") == "hallucination", text


def test_prompt_echo_is_dropped(site):
    prompt = "домой кухня стоп привет"
    assert tau.accept(site, NOW, "кухня домой", prompt) == "echo"
    assert tau.accept(site, NOW + 60, "кухня и гости", prompt) == "stored"


def test_overlap_repeat_within_window_is_a_duplicate(site):
    assert tau.accept(site, NOW, "Как дела?", "") == "stored"
    assert tau.accept(site, NOW + 7, "Как дела?", "") == "duplicate"
    assert tau.accept(site, NOW + 60, "Как дела?", "") == "stored"


def test_stored_line_has_timestamp_and_text_only(site):
    tau.accept(site, NOW, "Открой окно", "")
    rows = tau.read_day(site, DAY)
    assert len(rows) == 1
    assert set(rows[0]) == {"epoch", "t", "text"}
    assert rows[0]["text"] == "Открой окно"
    assert rows[0]["t"] == tau.hhmmss(NOW)


def test_store_directory_is_private(site):
    tau.accept(site, NOW, "Открой окно", "")
    d = tau.private_dir(site)
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tau._day_path(site, DAY)).st_mode) == 0o600


def test_coverage_and_empty_day_message(site):
    assert tau.coverage_pct(43200) == 50.0
    assert tau.coverage_pct(999999) == 100.0
    text = tau.digest_text(DAY, [], tau.coverage_pct(0))
    assert "Nothing heard, coverage 0.0%" in text


def test_digest_header_and_lines(site):
    rows = [{"t": "08:01:02", "text": "Доброе утро"}]
    text = tau.digest_text(DAY, rows, 42.5)
    lines = text.split("\n")
    assert lines[0].startswith(f"Text around us, {DAY}")
    assert "42.5%" in lines[0]
    assert lines[1] == "08:01:02 Доброе утро"


def test_split_keeps_lines_whole_and_under_limit():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    chunks = tau.split_for_telegram(text, limit=500)
    assert all(len(c) <= 500 for c in chunks)
    joined = "\n".join(chunks)
    assert joined == text


def test_split_hard_cuts_one_overlong_line():
    chunks = tau.split_for_telegram("a" * 1200, limit=500)
    assert [len(c) for c in chunks] == [500, 500, 200]


def test_delivery_records_only_when_every_chunk_is_sent(site):
    sent = []

    def ok(c):
        sent.append(c)
        return True

    assert tau.deliver(site, DAY, ["a", "b"], NOW, ok) is True
    assert sent == ["a", "b"]
    assert DAY in json.loads((tau.private_dir(site) / "delivered.json").read_text())


def test_failed_send_is_not_recorded_and_stays_retryable(site):
    def fail_second(c):
        return c == "a"

    assert tau.deliver(site, DAY, ["a", "b"], NOW, fail_second) is False
    assert not (tau.private_dir(site) / "delivered.json").exists() or DAY not in json.loads(
        (tau.private_dir(site) / "delivered.json").read_text()
    )


def test_purge_deletes_only_after_fourteen_days_from_delivery(site):
    tau.accept(site, NOW, "Открой окно", "")
    tau.deliver(site, DAY, ["x"], NOW, lambda c: True)
    assert tau.purge(site, NOW + 13 * 86400)["removed"] == 0
    assert tau._day_path(site, DAY).exists()
    assert tau.purge(site, NOW + 14 * 86400)["removed"] == 1
    assert not tau._day_path(site, DAY).exists()


def test_undelivered_day_is_kept_and_counted(site):
    tau.accept(site, NOW, "Открой окно", "")
    res = tau.purge(site, NOW + 30 * 86400)
    assert res == {"removed": 0, "kept_undelivered": 1}
    assert tau._day_path(site, DAY).exists()


def test_transcriber_output_flows_through_gates(site):
    # The fake transcriber stands in for whisper: a hallucination, a stop, then ordinary speech.
    script = iter(["Продолжение следует", "стоп", "Мы дома"])
    results = []
    now = NOW
    for _ in range(3):
        results.append(tau.accept(site, now, next(script), ""))
        now += 7
    assert results == ["hallucination", "stop", "suspended"]
    assert tau.read_day(site, DAY) == []


def test_prompt_hint_returns_the_word_not_the_sentence():
    assert tau.prompt_hint("Миша, включи свет") == "миша"
    assert tau.prompt_hint("hey MISHE") == "mishe"
    assert tau.prompt_hint("просто разговор") is None


def test_house_labels_need_a_house_or_device_word():
    # A person's feeling is not a house reading: no house word, no label.
    assert tau.house_labels("Мне холодно") == []
    assert tau.house_labels("Привет, как дела?") == []
    assert {"category": "cold", "room": "kitchen", "about": "temperature"} in tau.house_labels(
        "На кухне холодно")
    assert {"category": "dark", "room": "bedroom", "about": "light"} in tau.house_labels(
        "В спальне темно")
    assert {"category": "device_broken", "room": "livingroom", "about": "fault"} in tau.house_labels(
        "The router is broken in the living room")


def test_house_labels_never_carry_the_sentence_or_a_person():
    labels = tau.house_labels("Илья уходит из дома")
    assert labels == [{"category": "leaving", "room": None, "about": "motion"}]
    for l in labels:
        assert set(l) == {"category", "room", "about"}


def test_record_labels_keeps_only_categories_and_the_hint_word(site):
    rows = tau.record_labels(site, NOW, "Миша, на кухне холодно", tau.prompt_hint("Миша, на кухне холодно"))
    kinds = {(r["kind"], r["category"], r["room"]) for r in rows}
    assert ("hint", "миша", None) in kinds
    assert ("house", "cold", "kitchen") in kinds
    stored = [json.loads(x) for x in tau.label_store(site).read_text().splitlines()]
    assert stored == [dict(r, epoch=NOW, t=tau.hhmmss(NOW)) for r in rows]
    for r in stored:
        assert not any("холодно" in str(v) or "Миша" in str(v) for v in r.values())
        assert set(r) == {"epoch", "t", "kind", "category", "room", "about"}


def test_record_labels_writes_nothing_without_a_label(site):
    assert tau.record_labels(site, NOW, "Привет, как дела?") == []
    assert not tau.label_store(site).exists()

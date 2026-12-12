import json
from dataclasses import replace
import pytest
from mishe_tauftauf.feed import Feed, FeedEntry, parse_feed
from tests.records_binary import pin_records_binary
from tests.tape_binary import pin_tape_binary

pytestmark = pytest.mark.usefixtures("pin_tape_binary", "pin_records_binary")


def test_record_is_readable_and_replays(tmp_path):
    from mishe_tauftauf.records import payload
    entry = Feed(tmp_path).append_record("witness", "The dependency check found a missing producer.", {"producer": "garden"})
    assert '{' not in entry.body
    assert payload(entry) == {"producer": "garden"}
    assert payload(Feed(tmp_path).entries()[0]) == payload(entry)
    assert payload(parse_feed(Feed(tmp_path).read_bytes(), home=tmp_path)[0]) == payload(entry)


def test_legacy_payload_without_home():
    from mishe_tauftauf.records import payload
    assert payload(FeedEntry(1, "time", "seed", '[task-event] ready\n{"reason":"checked"}\nChecked.')) == {"reason": "checked"}


def test_feed_reader_does_not_hide_a_missing_committed_record(tmp_path):
    Feed(tmp_path).append_record('witness', 'The checked producer result is available for review.', {'checked': True})
    next((tmp_path / 'records').glob('*.json')).unlink()
    with pytest.raises(ValueError, match='record'):
        Feed(tmp_path).entries()


def test_ordinary_reference_cannot_publish_missing_evidence(tmp_path):
    from mishe_tauftauf.records import reference
    with pytest.raises(ValueError, match='record'):
        Feed(tmp_path).append('witness', 'The evidence supports this result.\n' + reference('a'*64))
    assert Feed(tmp_path).tail_sequence() == 0


def test_malformed_record_marker_cannot_bypass_admission(tmp_path):
    with pytest.raises(ValueError, match='record'):
        Feed(tmp_path).append('witness', 'Evidence is available for this checked result.\n[record]\trecords/missing.json')
    assert Feed(tmp_path).tail_sequence() == 0


def test_legacy_inline_payload_cannot_hide_a_missing_record(tmp_path):
    from mishe_tauftauf.records import payload, reference
    entry = FeedEntry(1, 'time', 'seed', '[task-event] ready\n{"reason":"checked"}\nChecked.\n' + reference('a'*64), tmp_path)
    with pytest.raises(ValueError, match='record|mixed'):
        payload(entry)


@pytest.mark.parametrize("damage", ["missing", "tampered", "symlink"])
def test_record_damage_fails_closed(tmp_path, damage):
    from mishe_tauftauf.records import payload
    entry = Feed(tmp_path).append_record("witness", "Checked producer evidence.", {"ok": True})
    path = next((tmp_path / "records").glob("*.json"))
    if damage == "missing":
        path.unlink()
    elif damage == "tampered":
        path.chmod(0o600)
        path.write_text('{}')
    else:
        data = path.read_bytes()
        path.unlink()
        outside = tmp_path / "outside.json"
        outside.write_bytes(data)
        path.symlink_to(outside)
    with pytest.raises(ValueError):
        payload(entry)


def test_reference_requires_home_and_canonical_path(tmp_path):
    from mishe_tauftauf.records import payload
    entry = Feed(tmp_path).append_record("witness", "Checked evidence.", {"ok": True})
    with pytest.raises(ValueError):
        payload(replace(entry, home=None))
    with pytest.raises(ValueError):
        payload(replace(entry, body=entry.body.replace("records/", "records/../")))


def test_orphan_has_no_feed_effect(tmp_path):
    from mishe_tauftauf.records import prepare
    prepare(tmp_path, {"identity": "orphan"})
    assert Feed(tmp_path).entries() == []

def test_record_explanation_tag_line_is_rejected_before_any_record_is_written(tmp_path):
    from mishe_tauftauf.feed import FeedError
    with pytest.raises(FeedError, match=r"\[record\] citing lines"):
        Feed(tmp_path).append_record("witness", "Wrapped prose\n[record] citing lines.", {"ok": True})
    assert not (tmp_path / "records").exists()
    assert Feed(tmp_path).entries() == []


def test_task_event_converts_inline_payload(tmp_path):
    from mishe_tauftauf.records import payload
    data = {"reason": "Producer completed verification.", "evidence": "/tmp/check", "evidence_sha256": "a" * 64}
    entry = Feed(tmp_path).append_task_control("garden", "[task-event] checked\n" + json.dumps(data))
    assert "Producer completed verification." in entry.body
    assert '{' not in entry.body
    assert payload(entry) == data


def test_invalid_control_does_not_store_record(tmp_path):
    with pytest.raises(ValueError):
        Feed(tmp_path).append_task_control("garden", '[task-event] checked\n{}')
    assert not (tmp_path / "records").exists()


def test_records_directory_symlink_rejected(tmp_path):
    from mishe_tauftauf.records import prepare
    outside = tmp_path / "outside"
    outside.mkdir()
    (tmp_path / "records").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        prepare(tmp_path, {"ok": True})
    assert list(outside.iterdir()) == []


def test_record_size_and_existing_corruption_rejected(tmp_path):
    from mishe_tauftauf.records import prepare
    with pytest.raises(ValueError):
        prepare(tmp_path, {"large": "a" * (1024 * 1024)})
    ref = prepare(tmp_path, {"ok": True})
    assert prepare(tmp_path, {"ok": True}) == ref
    path = next((tmp_path / "records").glob("*.json"))
    path.chmod(0o600)
    path.write_text('{}')
    with pytest.raises(ValueError):
        prepare(tmp_path, {"ok": True})


def test_home_does_not_affect_entry_equality(tmp_path):
    a = FeedEntry(1, "time", "seed", "Checked.")
    assert replace(a, home=tmp_path) == a

def test_entries_fills_the_caller_payload_sink_and_keeps_the_return_type(tmp_path):
    feed = Feed(tmp_path)
    feed.append_record('witness', 'Checked evidence.', {'checked': True})
    feed.append('seed', '[work] channel=witness wake=1 observation=2 result=verified continue=0')
    feed.append('witness', 'Legacy note.\n{"legacy": true}')
    sink = {}
    entries = feed.entries(payloads=sink)
    assert [entry.sequence for entry in entries] == [1, 2, 3]
    assert sink == {1: {'checked': True}}


def test_entries_sink_still_fails_closed_on_a_corrupt_record(tmp_path):
    feed = Feed(tmp_path)
    feed.append_record('witness', 'Checked evidence.', {'checked': True})
    record = next((tmp_path / 'records').glob('*.json'))
    record.chmod(0o600)
    record.write_text(json.dumps({'version': 1, 'kind': 'event', 'payload': {'checked': False}}),
                       encoding='utf-8')
    with pytest.raises(ValueError, match='checksum'):
        feed.entries(payloads={})


def test_entries_sink_stays_empty_on_a_cache_hit(tmp_path):
    feed = Feed(tmp_path)
    feed.append_record('witness', 'Checked evidence.', {'checked': True})
    first_sink = {}
    first = feed.entries(payloads=first_sink)
    assert first_sink == {1: {'checked': True}}
    second_sink = {}
    second = feed.entries(payloads=second_sink)
    assert second == first
    assert second_sink == {}, "a read served from the entries cache verifies nothing"

def test_record_verifier_writes_every_marker_layout(tmp_path):
    # The fast path skips splitlines only for a marker at column 0; an
    # indented or mid-line marker must still be recognized, and a body that
    # only mentions the marker mid-line must still be rejected by the line test.
    from mishe_tauftauf.records import reference
    from mishe_tauftauf.feed import _VerificationPass
    ref = reference('a' * 64)
    bodies = [ref, 'Prose.\n' + ref, 'Prose.\n  ' + ref, 'Prose mentioning [record] mid-line.']
    written = []
    verifier = _VerificationPass()
    verifier._child_for = lambda entry: type('C', (), {'write': staticmethod(written.append)})
    entries = [FeedEntry(n, 'time', 'seed', body, tmp_path) for n, body in enumerate(bodies, 1)]
    verifier.verify(entries)
    assert [entry.sequence for entry in written] == [1, 2, 3]


def test_view_entries_verification_is_opt_in_for_presentation(tmp_path):
    # The pane mail read shows bodies as text only; it must not pay for the
    # child-spawning verification pass on every chat.log append (the
    # plant-cpu-throttle view-host load). The default read still verifies.
    from mishe_tauftauf.plant_view import _mail_lines
    feed = Feed(tmp_path)
    feed.append_record('health', '[dm] to=genome\nsee the checked result', {'ok': True})
    assert 'checked result' in feed.view_entries(start=1)[0].body
    assert 'checked result' in feed.view_entries(start=1, verify_records=False)[0].body
    lines = _mail_lines(tmp_path, 'genome', 1)
    assert lines[0].startswith('Unread mail for genome: 1')
    assert 'checked result' in lines[1]

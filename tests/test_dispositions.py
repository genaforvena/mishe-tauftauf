"""Dispositions and edge-triggered model-change alerts.

Controlled failures: a persisting finding sends once, escalates on an age
ladder to a wider resolver, goes quiet under an unexpired disposition, returns
when that expires, and never goes quiet because a record or memory is broken.
"""
from __future__ import annotations

import pytest

from mishe_tauftauf import dispositions
from mishe_tauftauf.state_files import write_json

T0 = 1_000_000.0


def test_edge_sends_once_then_ladder():
    state = {}
    assert dispositions.edge(state, "a", "r", now=T0) == (0, T0)
    assert dispositions.edge(state, "a", "r", now=T0 + 120) is None
    assert dispositions.edge(state, "a", "r", now=T0 + 3599) is None
    assert dispositions.edge(state, "a", "r", now=T0 + 3600)[0] == 1
    assert dispositions.edge(state, "a", "r", now=T0 + 3700) is None
    assert dispositions.edge(state, "a", "r", now=T0 + 6 * 3600)[0] == 2
    assert dispositions.edge(state, "a", "r", now=T0 + 24 * 3600)[0] == 3
    assert dispositions.edge(state, "a", "r", now=T0 + 25 * 3600) is None
    assert dispositions.edge(state, "a", "r", now=T0 + 48 * 3600)[0] == 4


def test_changed_signature_is_a_new_finding():
    state = {}
    dispositions.edge(state, "a", "r1", now=T0)
    assert dispositions.edge(state, "a", "r2", now=T0 + 60) == (0, T0 + 60)


def test_disposition_expires_and_requires_evidence(tmp_path):
    dispositions.set_disposition(tmp_path, "model-change:x", "known", "health", "probe ok", ttl=100, now=T0)
    assert dispositions.active(tmp_path, "model-change:x", now=T0 + 99)
    assert dispositions.active(tmp_path, "model-change:x", now=T0 + 100) is None
    with pytest.raises(ValueError):
        dispositions.set_disposition(tmp_path, "k", "benign", "health", "", ttl=10)
    with pytest.raises(ValueError):
        dispositions.set_disposition(tmp_path, "k", "benign", "health", "e", ttl=0)
    with pytest.raises(ValueError):
        dispositions.set_disposition(tmp_path, "k", "mute", "health", "e", ttl=10)


def test_signal_prefixed_key_is_refused(tmp_path):
    # 2026-12-08: note3-body-app's answer was recorded as "signal:note3-body-app", which every
    # reader misses (they look up the bare name), so the signal stayed unanswered while a
    # valid-looking record sat on disk. The write must fail instead of storing a shadow key.
    with pytest.raises(ValueError, match="bare name"):
        dispositions.set_disposition(tmp_path, "signal:note3-body-app", "known", "senses", "e", ttl=3600, now=T0)
    assert dispositions.listing(tmp_path) == []


def test_suffixed_key_matching_a_registered_signal_is_refused(tmp_path):
    # 2026-12-25: wake-waste's answer was stored as "wake-waste:iceman-429"; signal readers
    # look up the bare name, so signal-coverage said "no disposition" while the record existed.
    (tmp_path / "signals").mkdir()
    write_json(tmp_path / "signals" / "registry.json", {"wake-waste": {"max_age": 60}})
    with pytest.raises(ValueError, match="bare name"):
        dispositions.set_disposition(tmp_path, "wake-waste:iceman-429", "known", "steward",
                                     "429", ttl=3600, now=T0)
    assert dispositions.listing(tmp_path, now=T0) == []
    # a finding key whose prefix is not a registered signal still stores as an exact answer
    dispositions.set_disposition(tmp_path, "finding:abc", "known", "steward", "ok", ttl=3600, now=T0)
    assert dispositions.active(tmp_path, "finding:abc", now=T0)


def test_broken_record_never_mutes(tmp_path):
    (tmp_path / "dispositions").mkdir()
    (tmp_path / "dispositions" / "model-change_x.json").write_text("{not json")
    assert dispositions.active(tmp_path, "model-change:x") is None
    assert dispositions.listing(tmp_path)[0]["state"] == "unreadable"
    assert dispositions.parked_roles(tmp_path) == []


def test_parked_roles(tmp_path):
    dispositions.park(tmp_path, "body-research", "operator", "budget", ttl=3600, now=T0)
    assert dispositions.parked_roles(tmp_path, now=T0 + 1) == ["body-research"]
    assert dispositions.parked(tmp_path, "body-research", now=T0 + 1)
    assert not dispositions.parked(tmp_path, "witness", now=T0 + 1)
    assert dispositions.parked_roles(tmp_path, now=T0 + 3600) == []   # expiry returns the UNKNOWN
    with pytest.raises(ValueError):
        dispositions.set_disposition(tmp_path, "x", "parked", "o", "e", ttl=10)


def test_parked_key_and_kind_must_agree(tmp_path):
    # 2026-12-08: `set parked:ROLE known` stored an answer that parked() read as the role being
    # absent while active(ROLE) found nothing. Only park() may write a parked: key.
    with pytest.raises(ValueError, match="parked: key is a parked record"):
        dispositions.set_disposition(tmp_path, "parked:demo", "known", "o", "e", ttl=10, now=T0)
    with pytest.raises(ValueError, match="parked: key is a parked record"):
        dispositions.set_disposition(tmp_path, "parked:demo", "benign", "o", "e", ttl=10, now=T0)
    with pytest.raises(ValueError, match="key is parked:ROLE"):
        dispositions.set_disposition(tmp_path, "demo", "parked", "o", "e", ttl=10, now=T0, role="demo")
    with pytest.raises(ValueError, match="key is parked:ROLE"):
        dispositions.set_disposition(tmp_path, "parked:other", "parked", "o", "e", ttl=10, now=T0, role="demo")
    assert dispositions.listing(tmp_path) == []
    dispositions.park(tmp_path, "demo", "o", "e", ttl=10, now=T0)
    assert dispositions.parked(tmp_path, "demo", now=T0 + 1)



def test_malformed_parked_record_never_parks_a_role(tmp_path):
    """Witness 127059 controlled failure: a parked record missing owner/evidence,
    or whose role disagrees with its key, must leave the role missing (a failure)."""
    import json
    root = tmp_path / "dispositions"
    root.mkdir()
    good = {"key": "parked:a", "kind": "parked", "role": "a", "owner": "o", "evidence": "e",
            "created": T0, "recheck_at": T0 + 3600}
    cases = {
        "no_owner.json": {k: v for k, v in good.items() if k != "owner"} | {"key": "parked:b", "role": "b"},
        "blank_evidence.json": good | {"key": "parked:c", "role": "c", "evidence": "  "},
        "role_mismatch.json": good | {"key": "parked:d", "role": "e"},
        "no_recheck.json": {k: v for k, v in good.items() if k != "recheck_at"} | {"key": "parked:f", "role": "f"},
    }
    for name, record in cases.items():
        (root / name).write_text(json.dumps(record))
    (root / "parked_a.json").write_text(json.dumps(good))
    assert dispositions.parked_roles(tmp_path, now=T0 + 1) == ["a"]
    for role in "bcdef":
        assert not dispositions.parked(tmp_path, role, now=T0 + 1)
    assert all(row.get("kind") != "parked" or row.get("role") == "a"
               for row in dispositions.listing(tmp_path, now=T0 + 1))


def test_misfiled_record_never_parks_a_role(tmp_path):
    """Witness 127818 controlled failure: a well-formed parked:witness record stored
    under another file name must not park witness; it is listed as unreadable."""
    import json
    root = tmp_path / "dispositions"
    root.mkdir()
    record = {"key": "parked:witness", "kind": "parked", "role": "witness", "owner": "health",
              "evidence": "test", "created": T0, "recheck_at": T0 + 3600}
    (root / "other.json").write_text(json.dumps(record))
    assert dispositions.parked_roles(tmp_path, now=T0 + 1) == []
    assert not dispositions.parked(tmp_path, "witness", now=T0 + 1)
    rows = dispositions.listing(tmp_path, now=T0 + 1)
    assert rows == [{"file": "other.json", "state": "unreadable"}]
    # The correctly named record for the same key still parks the role.
    (root / "parked_witness.json").write_text(json.dumps(record))
    assert dispositions.parked_roles(tmp_path, now=T0 + 1) == ["witness"]


class FakeFeed:
    sent = []

    def __init__(self, home):
        pass

    def append_runtime_once(self, source, body):
        FakeFeed.sent.append(body)


def test_coverage_is_opt_in_and_recorded(tmp_path):
    """A verdict-coverage answer is explicit in the record; a default answer has no coverage field."""
    plain = dispositions.set_disposition(tmp_path, "gate", "known", "operator", "one incident", ttl=60, now=T0)
    assert "coverage" not in plain
    wide = dispositions.set_disposition(tmp_path, "gate", "known", "operator", "whole verdict", ttl=60, now=T0,
                                        coverage="verdict")
    assert wide["coverage"] == "verdict"
    assert dispositions.active(tmp_path, "gate", now=T0 + 1)["coverage"] == "verdict"


def test_coverage_is_refused_for_a_parked_record_or_an_unknown_word(tmp_path):
    with pytest.raises(ValueError, match="coverage must be absent or 'verdict'"):
        dispositions.set_disposition(tmp_path, "gate", "known", "o", "e", ttl=60, coverage="everything")
    with pytest.raises(ValueError, match="coverage belongs to a known answer"):
        dispositions.set_disposition(tmp_path, "demo", "parked", "o", "e", ttl=60, role="demo", coverage="verdict")


def test_verdict_coverage_refuses_a_suffixed_key(tmp_path):
    # 2026-12-19: operator recorded gpu-free:voice-clone-2gib-flap with coverage=verdict; owed
    # looks the signal up by its bare name, so it damped nothing and gpu-free re-owed at the
    # reoffer. Signal names cannot contain ':', so refuse a key no signal reader looks up.
    with pytest.raises(ValueError, match="bare name"):
        dispositions.set_disposition(tmp_path, "gpu-free:voice-clone-2gib-flap", "known", "operator", "e",
                                     ttl=3600, now=T0, coverage="verdict")
    assert dispositions.listing(tmp_path) == []


def test_verdict_coverage_refuses_a_non_state_signal(tmp_path):
    # 2026-12-27: health recorded coverage=verdict on egress-imac-rozalia (wake_on=change).
    # owed.check gates its verdict damper on state_wake and yielding.settle only swaps
    # the reoffer for a disposition recheck on a state signal, so the answer damped
    # nothing and an hourly reoffer kept waking health after a new UNKNOWN turn.
    write_json(tmp_path / "signals" / "registry.json", {
        "flap": {"max_age": 900, "subscribers": ["health"], "wake_on": "change"},
        "gate": {"max_age": 900, "subscribers": ["health"], "wake_on": "state"},
    })
    with pytest.raises(ValueError, match="wake_on=state"):
        dispositions.set_disposition(tmp_path, "flap", "known", "health", "e", ttl=3600, now=T0,
                                     coverage="verdict")
    assert dispositions.listing(tmp_path) == []
    ok = dispositions.set_disposition(tmp_path, "gate", "known", "health", "e", ttl=3600, now=T0,
                                      coverage="verdict")
    assert ok["coverage"] == "verdict"


def test_unreadable_coverage_field_is_not_an_answer(tmp_path):
    """A record with a coverage word no reader understands must not mute the finding."""
    write_json(tmp_path / "dispositions" / "gate.json",
               dict(key="gate", kind="known", owner="o", evidence="e", created=T0, recheck_at=T0 + 100,
                    coverage="everything"))
    assert dispositions.active(tmp_path, "gate", now=T0 + 1) is None

"""Ownership comparison for wall notes: the approved wall-text adapter."""
import hashlib
import pytest
from mishe_tauftauf.wall_text import decode_audit_entries, dm_recipient, document_digest, first_line, is_peer_copy, near_miss_dm


def test_identical_notes_are_a_peer_copy():
    assert is_peer_copy("Plan: verify the detector.", b"Plan: verify the detector.")


def test_trailing_blank_lines_are_not_authorship():
    peer = b"Plan: verify the detector.\n"
    assert is_peer_copy("Plan: verify the detector.\n\n\n", peer)
    assert is_peer_copy("Plan: verify the detector.", b"Plan: verify the detector.\n\n")
    assert is_peer_copy("Plan: verify the detector.\n", b"Plan: verify the detector.")


def test_a_content_difference_is_own_text():
    assert not is_peer_copy("Plan: verify the detector myself.", b"Plan: verify the detector.")


def test_an_interior_line_difference_is_own_text():
    assert not is_peer_copy("One.\n\nTwo.", b"One.\nTwo.")


def test_empty_notes_are_not_a_peer_copy_of_a_nonempty_wall():
    assert not is_peer_copy("", b"Plan: verify the detector.")
    assert not is_peer_copy("Plan: verify the detector.", b"")


def test_notes_without_trailing_newlines_match_an_unterminated_wall():
    assert is_peer_copy("Same evidence, new framing", b"Same evidence, new framing")


def test_non_ascii_notes_compare_as_utf8_bytes():
    assert is_peer_copy("Rückfrage an genome\n\n", "Rückfrage an genome".encode("utf-8") + b"\n")
    assert not is_peer_copy("Rückfrage an genome", b"R\xc3\xbcckfrage an genome.")


def test_document_digest_ignores_trailing_blank_lines():
    digest = document_digest("Plan: verify the detector.")
    assert digest == document_digest("Plan: verify the detector.\n\n\n")
    assert digest == hashlib.sha256(b"Plan: verify the detector.").hexdigest()
    assert digest != document_digest("Plan: verify the detectors.")


def test_decode_audit_entries_skips_blank_and_undecodable_lines():
    text = ('{"role": "genome", "digest": "aa"}\n'
            "\n"
            '{"role": "witness", "digest": "bb"}\n'
            '{"role": "broken"\n'
            '{"role": "health", "digest": "cc"}\n')
    assert decode_audit_entries(text) == [
        {"role": "genome", "digest": "aa"},
        {"role": "witness", "digest": "bb"},
        {"role": "health", "digest": "cc"},
    ]


def test_decode_audit_entries_of_empty_text_is_empty():
    assert decode_audit_entries("") == []


def test_names_sender_matches_whole_role_token_only():
    from mishe_tauftauf.wall_text import names_sender
    assert names_sender("ask genome about it", "genome")
    assert not names_sender("ask genome-2 about it", "genome")
    assert not names_sender("ask xgenome about it", "genome")


def test_reviewer_model_is_trimmed_and_must_be_a_haiku_id():
    from mishe_tauftauf.wall_text import checked_reviewer_model
    assert checked_reviewer_model("  claude-haiku-5-5 \n", "test") == "claude-haiku-5-5"
    with pytest.raises(ValueError):
        checked_reviewer_model("claude-opus-5-5", "test")


def test_reviewer_command_uses_the_checked_model_id():
    from mishe_tauftauf import wall_review
    cmd = wall_review.reviewer_command(" claude-haiku-5-5 ")
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    with pytest.raises(ValueError):
        wall_review.reviewer_command("claude-sonnet-5-5")


def test_dm_recipient_natural_and_canonical_forms_survive_the_cached_fast_path():
    roles = ("genome", "senses")
    # canonical [dm] line; malformed line stays rejected
    assert dm_recipient("[dm] to=genome\nhi", "senses", roles) == "genome"
    assert dm_recipient("[dm] to=senses\nhi", "senses", roles) is None
    assert dm_recipient("[dm] to=Genome\nhi", "senses", roles) is None
    # natural prose names only a declared role, never the sender itself
    assert dm_recipient("senses to genome: hi", "senses", roles) == "genome"
    assert dm_recipient("To genome: hi", "mind/senses", roles) == "genome"
    assert dm_recipient("genome to genome: hi", "genome", roles) is None
    assert dm_recipient("to undeclared: hi", "senses", roles) is None
    # first lines without a literal "to" never match
    assert dm_recipient("tokens and totals", "senses", roles) is None
    assert dm_recipient("", "senses", roles) is None


def test_first_line_is_exactly_splitlines_first_over_every_break_character():
    # str.splitlines breaks on these besides LF; the fast path must agree on all
    for text in ("", "\n", "a", "a\nb", "a\r\nb", "a\rb", "a\vb", "a\fb",
                 "a\x1cb", "a\x1db", "a\x1eb", "a\x85b", "a\u2028b", "a\u2029b",
                 "\x85first\nsecond", "\rfirst\nsecond", "x\u2028y\nz"):
        assert first_line(text) == (text.splitlines()[0] if text else ""), repr(text)


def test_near_miss_dm_warns_for_every_unaddressed_dm_first_line():
    # 2026-12-10 census over the real tape: a trailing ':' or '.' after the role, or the bare
    # token on its own line, was silent while the canonical form with words after it warned.
    assert near_miss_dm("[dm] to=docs one line") == "docs"
    assert near_miss_dm("[dm] to=docs: body") == "docs:"
    assert near_miss_dm("[dm] to=docs.\nbody") == "docs."
    # a well-formed line parses no differently here; the caller warns only after dm_recipient found no recipient
    assert near_miss_dm("[dm] to=docs\nbody") == "docs"
    assert near_miss_dm("[dm] to=../escape\nbad") == "../escape"
    assert near_miss_dm("ordinary note\n[dm] to=docs") is None
    # 2026-12-10 variant census: bracketless and colon syntaxes were silent while a
    # declared peer was named (307236 health->pub, 303248 operator->steward).
    assert near_miss_dm("[dm] operator: host-capacity loop") == "operator:"
    assert near_miss_dm("DM to=pub: failed-mishe-wake-pub-service") == "pub:"
    assert near_miss_dm("dm to=genome: Health rechecked") == "genome:"
    assert near_miss_dm("[DM] to=genome x") == "genome"
    assert near_miss_dm("[dm] containment: re-check") == "containment:"
    assert near_miss_dm("") is None

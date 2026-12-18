"""The RouterAI chat body: the text to speak, a cut-off answer, and the credits it reported."""
import json

import pytest

from mishe_tauftauf import routerai_chat_text as rai


def _body(content, finish="stop", cost=0.02, reasoning=None):
    return json.dumps({"choices": [{"finish_reason": finish,
                                    "message": {"content": content, "reasoning": reasoning}}],
                       "usage": {"cost": cost}}).encode()


def test_the_spoken_text_is_the_message_content():
    assert rai.reply(_body("Да, могу.")) == "Да, могу."


def test_a_reasoning_model_cut_by_the_budget_is_truncated_not_empty():
    """Measured 2026-12-18: reasoning fills first, so a 20-token probe returned content ""."""
    body = _body("", finish="length", reasoning="The user is asking me to say")
    assert rai.reply(body) == ""
    assert rai.truncated(body) is True


def test_a_finished_empty_answer_is_not_reported_as_truncated():
    body = _body("", finish="stop")
    assert rai.truncated(body) is False


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"choices": []}', b'{"choices": [1]}',
                                  b'{"choices": [{"message": "text"}]}',
                                  b'{"choices": [{"message": {"content": null}}]}'])
def test_a_body_that_is_not_the_expected_shape_gives_no_text(body):
    assert rai.reply(body) == "" and rai.truncated(body) is False and rai.cost(body) is None


@pytest.mark.parametrize("body,expected", [(_body("x", cost=0.02), 0.02),
                                           (_body("x", cost=None), None),
                                           (_body("x", cost=True), None),
                                           (b"{}", None)])
def test_a_missing_cost_is_unknown_never_zero(body, expected):
    assert rai.cost(body) == expected

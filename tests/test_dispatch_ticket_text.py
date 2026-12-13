from mishe_tauftauf import dispatch_ticket_text as text


def test_ticket_number_decodes_the_queue_number():
    assert text.ticket_number(".dispatch.ticket-00000042") == 42


def test_ticket_number_without_the_prefix_is_none():
    assert text.ticket_number("dispatch.ticket-42") is None
    assert text.ticket_number("other-42") is None


def test_ticket_number_without_digits_is_none():
    assert text.ticket_number(".dispatch.ticket-") is None
    assert text.ticket_number(".dispatch.ticket-abc") is None

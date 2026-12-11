from mishe_tauftauf import lock_text


def test_holder_line_is_one_bounded_line():
    record = "pid=4242 since=2026-12-11T09:02:00Z argv=holder --arg\n"
    assert lock_text.holder_line(record) == "pid=4242 since=2026-12-11T09:02:00Z argv=holder --arg"


def test_holder_line_collapses_inner_newlines_and_long_argv():
    # A holder's argv can itself contain a newline and is unbounded before the cap.
    line = lock_text.holder_line("pid=1 argv=a\nb " + "x" * 1000)
    assert line.startswith("pid=1 argv=a b ") and "\n" not in line
    assert len(line) == lock_text.HOLDER_LIMIT


def test_holder_line_of_an_empty_record_is_empty():
    assert lock_text.holder_line("") == ""

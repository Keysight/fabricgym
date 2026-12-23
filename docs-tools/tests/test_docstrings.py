from fabricgym_docs.docstrings import parse_docstring


def test_summary_and_body():
    d = parse_docstring("One line\nwrapped.\n\nSecond paragraph.\n\nThird.")
    assert d.summary == "One line wrapped."
    assert d.body == "Second paragraph.\n\nThird."
    assert d.has_detail


def test_summary_only_has_no_detail():
    d = parse_docstring("Just this.")
    assert d.summary == "Just this." and d.body == "" and not d.has_detail


def test_since_is_read_and_removed():
    d = parse_docstring("Thing.\n\nMore.\n\nSince: v0.16.0\n")
    assert d.since == "v0.16.0" and d.since_count == 1
    assert "Since" not in d.body


def test_two_since_lines_are_counted():
    assert parse_docstring("X.\n\nSince: v0.16.0\nSince: v0.17.0").since_count == 2


def test_sections():
    d = parse_docstring(
        "Run it.\n\nArgs:\n    n: how many.\n        Really.\n\n"
        "Returns:\n    The total.\n\nRaises:\n    ValueError: when n is negative.\n\n"
        "Example:\n    >>> run(2)\n    4\n"
    )
    assert d.params == {"n": "how many. Really."}
    assert d.returns == "The total."
    assert d.raises == (("ValueError", "when n is negative."),)
    assert d.examples and ">>> run(2)" in d.examples[0]
    assert d.has_detail  # an example is detail


def test_empty():
    for text in (None, "", "   \n"):
        d = parse_docstring(text)
        assert d.summary == "" and d.since is None and not d.has_detail


def test_a_parameter_keeps_its_body_apart_from_its_summary():
    d = parse_docstring("Run.\n\nArgs:\n    n: How\n        many.\n\n        Counted from one.\n")
    assert d.params == {"n": "How many."} and d.param_bodies == {"n": "Counted from one."}


def test_since_read_from_any_position_and_unspaced():
    doc = parse_docstring("Summary.\n\nSince:v0.16.0\n\nMore detail.")
    assert doc.since == "v0.16.0" and "Since" not in doc.body and "More detail." in doc.body

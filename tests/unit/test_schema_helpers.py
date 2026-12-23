import pytest

from fabricgym._utils.schema import strip_since

pytestmark = pytest.mark.unit


def test_strip_since_removes_the_trailing_version_line_everywhere():
    schema = {
        "description": "Summary.\n\nSince: v0.16.0",
        "$defs": {"X": {"description": "Other.\n\nMore.\n\nSince: v1.2.3", "properties": {}}},
        "anyOf": [{"description": "Item.\n\nSince: v0.16.0"}],
    }
    assert strip_since(schema) == {
        "description": "Summary.",
        "$defs": {"X": {"description": "Other.\n\nMore.", "properties": {}}},
        "anyOf": [{"description": "Item."}],
    }


def test_strip_since_leaves_other_text_and_non_descriptions_alone():
    schema = {"description": "Since: is a word here.", "default": "Since: v0.16.0", "title": "T"}
    assert strip_since(schema) == schema


def test_a_cli_params_schema_has_no_version_line():
    from pydantic import BaseModel

    class P(BaseModel):
        """A parameter set.

        Since: v0.16.0
        """

        x: int = 1

    assert "Since" not in strip_since(P.model_json_schema())["description"]


def test_strip_since_removes_a_version_line_anywhere_and_unspaced():
    schema = {
        "description": "Summary.\n\nSince: v0.16.0\n\nMore detail.",
        "properties": {"a": {"description": "Field.\n  Since:v0.16.0"}},
    }
    assert strip_since(schema) == {
        "description": "Summary.\n\nMore detail.",
        "properties": {"a": {"description": "Field."}},
    }


def test_the_strip_and_the_docs_site_share_one_pattern():
    from fabricgym._utils.schema import SINCE_RE

    for text in ("Since: v0.16.0", "  Since:v0.16.0", "A.\n\nSince: v1.2.3\n\nB."):
        assert SINCE_RE.search(text)
        assert "Since" not in strip_since({"description": text})["description"]
    assert not SINCE_RE.search("Since: is a word here.")

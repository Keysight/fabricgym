from fabricgym_docs.schema_page import render_type


def test_a_type_list_renders_as_a_union_without_null():
    assert render_type({"type": ["string", "integer"]}, {}) == "str \\| int"
    assert render_type({"type": ["string", "null"]}, {}) == "str"


def test_a_nullable_object_keeps_its_value_type():
    node = {"type": ["object", "null"], "additionalProperties": {"type": "string"}}
    assert render_type(node, {}) == "dict[str, str]"


def test_a_type_list_of_only_null_is_null():
    assert render_type({"type": ["null"]}, {}) == "null"

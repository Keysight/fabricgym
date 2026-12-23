import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.spec import ExplicitGraphSpec
from fabricgym._domain.fabric.templates.explicit import explicit_template_definition


def _graph_spec() -> ExplicitGraphSpec:
    return ExplicitGraphSpec.model_validate(
        {
            "nodes": [
                {"name": "spine1", "role": "spine"},
                {"name": "leaf1", "role": "leaf"},
                {"name": "h1", "role": "host"},
            ],
            "links": [
                {"a": ["spine1", 1], "b": ["leaf1", 1]},
                {"a": ["leaf1", 2], "b": ["h1", 1]},
            ],
        }
    )


def test_to_expanded_graph_roles_and_default_tiers():
    g = _graph_spec().to_expanded_graph()
    by_name = {n.name: n for n in g.nodes}
    assert by_name["spine1"].role == NodeRole.SPINE and by_name["spine1"].tier == 1
    assert by_name["leaf1"].tier == 0
    assert by_name["h1"].tier == -1
    assert len(g.links) == 2


def test_port_collision_rejected():
    spec = ExplicitGraphSpec.model_validate(
        {
            "nodes": [
                {"name": "a", "role": "leaf"},
                {"name": "b", "role": "host"},
                {"name": "c", "role": "host"},
            ],
            "links": [
                {"a": ["a", 1], "b": ["b", 1]},
                {"a": ["a", 1], "b": ["c", 1]},
            ],
        }
    )
    with pytest.raises(ValueError, match="port 1 on node 'a' used by 2 links"):
        spec.to_expanded_graph()


def test_dangling_link_rejected():
    spec = ExplicitGraphSpec.model_validate(
        {
            "nodes": [{"name": "a", "role": "leaf"}],
            "links": [{"a": ["a", 1], "b": ["ghost", 1]}],
        }
    )
    with pytest.raises(ValueError, match="unknown node"):
        spec.to_expanded_graph()


def test_template_definition_wraps_prebuilt_graph():
    g = _graph_spec().to_expanded_graph()
    defn = explicit_template_definition(g)
    assert defn.name == "explicit"
    assert defn.template_factory().expand() is g

"""Render one of our own fabrics to clab YAML, import it back, and require
the same node/role/link graph (import self-consistency)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

from fabricgym._application.clab_importer import import_lab
from fabricgym._application.fabric_build import build_topology
from fabricgym._application.fabric_resolver import resolve_spec
from fabricgym._cli.fabric import _discover_profiles_from_binding
from fabricgym._domain.fabric.site import LOCAL_SITE
from fabricgym._domain.fabric.spec import FabricSpec
from fabricgym._infrastructure.clab_import.parser import parse_clab_yaml
from fabricgym._infrastructure.fabric.addressing import AddressAllocator
from fabricgym._infrastructure.fabric.containerlab_renderer import ContainerlabRenderer

REPO = Path(__file__).resolve().parents[3]


def _render_fabric(spec_path: Path, read_dirs: list[Path]):
    """Build + render a fabric spec via the real chain:
    `fabricgym fabric build` (fabricgym/_cli/fabric.py `build`) followed by the
    render step `fabricgym fabric deploy` uses
    (NewContainerlabDeployer.deploy -> ContainerlabRenderer.render_full)."""
    resolved = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=read_dirs)
    graph = resolved.template_defn.template_factory().expand(**resolved.params)

    profiles, _paths = _discover_profiles_from_binding(resolved.role_binding, read_dirs)
    bound = build_topology(
        name=resolved.name,
        template_defn=resolved.template_defn,
        params=dict(resolved.params),
        role_binding=resolved.role_binding,
        profiles=profiles,
        platform_name=resolved.platform_name,
        platform_mapping=resolved.platform_mapping,
        inventory=resolved.inventory,
        binding_label=resolved.binding_label,
        config_read_dirs=read_dirs,
        link_addresses=resolved.link_addresses,
    )
    plan = AddressAllocator(resolved.platform_mapping.addressing).allocate(bound)
    rendered = ContainerlabRenderer(resolved.platform_mapping).render_full(bound, plan)
    return bound, graph, rendered


def _render_own_fabric(spec_name: str, tmp_path):
    """Build + render one of our own shipped fabric examples."""
    spec_path = REPO / "fabric" / "examples" / spec_name
    read_dirs = [REPO / "fabric"]
    return _render_fabric(spec_path, read_dirs)


@pytest.mark.integration
def test_rendered_clab_reimports_to_same_graph(tmp_path):
    bound, graph, rendered = _render_own_fabric("containerlab-sonic-frr.yaml", tmp_path)

    lab = parse_clab_yaml(rendered.clab_yaml)
    result = import_lab(
        lab,
        name=None,
        role_overrides={},
        includes={},
        keep_configs=False,
        read_startup_config=None,
        emit_site=False,
    )
    imported = FabricSpec.model_validate(result.fabric)

    assert imported.graph is not None
    assert {(n.name, n.role) for n in imported.graph.nodes} == {
        (n.name, n.role.value) for n in graph.nodes
    }
    # Compare the MULTISET of unordered node-name pairs per link, not port
    # numbers: import renumbers ports per node, so port numbers are not an
    # invariant across the render -> import round trip, but which two nodes
    # are linked (and how many parallel links join them) is.
    imported_pairs = Counter(frozenset({lk.a[0], lk.b[0]}) for lk in imported.graph.links)
    original_pairs = Counter(frozenset({lk.src_node, lk.dst_node}) for lk in graph.links)
    assert imported_pairs == original_pairs
    # Each node comes back with the NOS it was built with (the profile kind),
    # including SONiC, which the renderer emits as a `linux` docker-sonic-vs node.
    assert {name: cfg["nos"] for name, cfg in result.fabric["nodes"].items()} == {
        n.name: n.kind for n in bound.nodes
    }


@pytest.mark.integration
def test_rendered_nodes_carry_role_as_clab_group(tmp_path):
    """The renderer must stamp `group: <role>` on every node it emits, so a
    hand-authored fabric whose node names don't match the importer's
    `_NAME_PATTERNS` heuristics (e.g. rack-local labels) still classifies
    cleanly on re-import."""
    bound, _graph, rendered = _render_own_fabric("containerlab-sonic-frr.yaml", tmp_path)

    parsed = yaml.safe_load(rendered.clab_yaml)
    nodes = parsed["topology"]["nodes"]
    for node in bound.nodes:
        assert nodes[node.name].get("group") == node.role.value, (
            f"{node.name}: expected group={node.role.value!r}, got {nodes[node.name].get('group')!r}"
        )


@pytest.mark.integration
def test_rendered_super_spine_and_rail_roles_reimport_correctly(tmp_path):
    """3-tier extension of the self-consistency invariant (I1): a fabric with
    super_spine and rail roles must round-trip render -> import with those
    roles intact, not silently folded to spine/leaf."""
    spec_data = {
        "fabric": "three-tier",
        "topology": "explicit",
        "graph": {
            "nodes": [
                {"name": "ss1", "role": "super_spine"},
                {"name": "sp1", "role": "spine"},
                {"name": "lf1", "role": "leaf"},
                {"name": "rl1", "role": "rail"},
                {"name": "h1", "role": "host"},
            ],
            "links": [
                {"a": ["ss1", 1], "b": ["sp1", 1]},
                {"a": ["sp1", 2], "b": ["lf1", 1]},
                {"a": ["lf1", 2], "b": ["rl1", 1]},
                {"a": ["rl1", 2], "b": ["h1", 1]},
            ],
        },
    }
    spec_path = tmp_path / "three-tier.yaml"
    spec_path.write_text(yaml.safe_dump(spec_data))
    _bound, graph, rendered = _render_fabric(spec_path, [REPO / "fabric"])

    lab = parse_clab_yaml(rendered.clab_yaml)
    result = import_lab(
        lab,
        name=None,
        role_overrides={},
        includes={},
        keep_configs=False,
        read_startup_config=None,
        emit_site=False,
    )
    imported = FabricSpec.model_validate(result.fabric)

    assert imported.graph is not None
    imported_set = {(n.name, n.role) for n in imported.graph.nodes}
    expected_set = {(n.name, n.role.value) for n in graph.nodes}
    assert imported_set == expected_set
    assert {r for _, r in imported_set} == {"super_spine", "spine", "leaf", "rail", "host"}

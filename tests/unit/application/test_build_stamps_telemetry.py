"""`build_topology` records each node's expected telemetry from its kind mapping."""

from __future__ import annotations

from pathlib import Path

from fabricgym._application.fabric_build import build_topology
from fabricgym._application.fabric_resolver import resolve_spec
from fabricgym._cli.fabric import _discover_profiles_from_binding
from fabricgym._domain.fabric.bound import BoundNode
from fabricgym._domain.fabric.site import LOCAL_SITE


def _build(example: str):
    rs = resolve_spec(Path(example), site=LOCAL_SITE, read_dirs=[Path("fabric")])
    profiles, _ = _discover_profiles_from_binding(rs.role_binding, [Path("fabric")])
    return build_topology(
        name="t",
        template_defn=rs.template_defn,
        params=dict(rs.params),
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_mapping.name,
        platform_mapping=rs.platform_mapping,
        inventory=None,
        binding_label=None,
    )


def test_build_stamps_linux_scaffold():
    bound = _build("fabric/examples/containerlab-linux-bgp.yaml")
    assert bound.nodes
    assert {tuple(n.telemetry or ()) for n in bound.nodes} == {("netdev",)}


def test_build_stamps_sonic_vs_with_netdev():
    bound = _build("fabric/examples/containerlab-sonic-bgp-bird.yaml")
    assert {tuple(n.telemetry or ()) for n in bound.nodes if n.kind == "sonic"} == {("netdev",)}


def test_old_bound_without_field_still_parses():
    node = BoundNode.model_validate(
        {
            "name": "h1",
            "role": "host",
            "tier": -1,
            "profile": "p",
            "kind": "linux",
            "nos_version": "1",
            "interfaces": [],
        }
    )
    assert node.telemetry is None

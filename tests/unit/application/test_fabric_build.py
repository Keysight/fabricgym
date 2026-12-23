"""build_topology core: allocate fills L3 in-memory; adopt/none leave it null."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._application.fabric_build import build_topology
from fabricgym._cli.fabric import _discover_profiles_from_binding


def _clab_inputs():
    from fabricgym._application.fabric_resolver import resolve_spec
    from fabricgym._domain.fabric.site import LOCAL_SITE

    rs = resolve_spec(
        Path("fabric/examples/containerlab-sonic-bgp-bird.yaml"),
        site=LOCAL_SITE,
        read_dirs=[Path("fabric")],
    )
    profiles, _ = _discover_profiles_from_binding(rs.role_binding, [Path("fabric")])
    return rs.template_defn, rs.role_binding, rs.params, profiles, rs.platform_mapping


def test_build_topology_allocate_fills_l3():
    template_defn, role_binding, params, profiles, platform_mapping = _clab_inputs()
    bound = build_topology(
        name="t",
        template_defn=template_defn,
        params=dict(params),
        role_binding=role_binding,
        profiles=profiles,
        platform_name="containerlab",
        platform_mapping=platform_mapping,
        inventory=None,
        binding_label=None,
    )
    assert bound.nodes and bound.links
    switch_ips = [
        i.ip for n in bound.nodes if n.role.value in ("spine", "leaf") for i in n.interfaces
    ]
    assert any(ip is not None for ip in switch_ips), "allocate should fill switch IPs"


@pytest.mark.parametrize("name", ["localhost", "localhost@site"])
def test_build_topology_refuses_the_reserved_name(name):
    template_defn, role_binding, params, profiles, platform_mapping = _clab_inputs()
    with pytest.raises(ValueError, match="reserved for the built-in localhost topology"):
        build_topology(
            name=name,
            template_defn=template_defn,
            params=dict(params),
            role_binding=role_binding,
            profiles=profiles,
            platform_name="containerlab",
            platform_mapping=platform_mapping,
            inventory=None,
            binding_label=None,
        )

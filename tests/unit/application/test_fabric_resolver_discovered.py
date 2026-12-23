import pytest

from fabricgym._application.fabric_resolver import resolve_inventory, resolve_template_and_graph
from fabricgym._domain.fabric.discovered import SiteDiscovered
from fabricgym._domain.fabric.site import SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec
from tests.platform_helpers import shipped_role_defaults


def _switch_spec() -> FabricSpec:
    return FabricSpec.model_validate(
        {
            "fabric": "phys",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        }
    )


def _switch_site(cables: list) -> SiteSpec:
    return SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical",
            "inventory": {
                "spines": ["spine-a.example.com", "spine-b.example.com"],
                "leaves": ["leaf-a.example.com", "leaf-b.example.com"],
                "credentials": "lab",
                "cables": cables,
            },
        }
    )


def _graph(spec: FabricSpec):
    _, graph = resolve_template_and_graph(spec)
    return graph


def test_authored_and_discovered_cables_merge_when_disjoint():
    # Authored + discovered cables reference disjoint `a` endpoints, so both
    # sides land in the effective cable plant — no silent precedence.
    inline = [{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]}]
    disjoint = [{"a": ["spine2", "Ethernet0"], "b": ["leaf2", "Ethernet0"]}]
    spec = _switch_spec()
    site = _switch_site(inline)
    discovered = SiteDiscovered(cables=disjoint)
    inv = resolve_inventory(
        spec,
        site,
        _graph(spec),
        role_defaults=shipped_role_defaults(site.where),
        discovered=discovered,
    )
    assert inv is not None
    links = [{"a": list(lk.a), "b": list(lk.b)} for lk in inv.links]
    assert inline[0] in links
    assert disjoint[0] in links
    assert len(links) == 2


def test_inline_cables_with_discovered_vrf_merged():
    # Authored + discovered cables merge (disjoint `a` endpoints); the
    # discovered VRF must still be merged onto the matching node — independent
    # of the cable-plant merge.
    inline = [{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]}]
    disjoint_cables = [{"a": ["spine2", "Ethernet99"], "b": ["leaf2", "Ethernet99"]}]
    vrf_map = {"eth1": "Vrf_fab1", "eth2": "Vrf_fab2"}
    spec = _switch_spec()
    site = _switch_site(inline)
    discovered = SiteDiscovered(cables=disjoint_cables, vrf={"leaf1": vrf_map})
    inv = resolve_inventory(
        spec,
        site,
        _graph(spec),
        role_defaults=shipped_role_defaults(site.where),
        discovered=discovered,
    )
    assert inv is not None
    links = [{"a": list(lk.a), "b": list(lk.b)} for lk in inv.links]
    assert inline[0] in links
    assert disjoint_cables[0] in links
    # VRF: discovered map merged onto the leaf1 node (fabric-name keyed, D7).
    assert inv.nodes["leaf1"].vrf_per_interface == vrf_map


def test_discovered_cables_used_when_authored_empty():
    spec = _switch_spec()
    site = _switch_site([])
    discovered = SiteDiscovered(
        cables=[{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]}],
        vrf={},
    )
    inv = resolve_inventory(
        spec,
        site,
        _graph(spec),
        role_defaults=shipped_role_defaults(site.where),
        discovered=discovered,
    )
    assert inv is not None
    assert [{"a": list(lk.a), "b": list(lk.b)} for lk in inv.links] == discovered.cables


def test_switch_fabric_empty_plant_is_tolerated():
    # No inline cables, no discovered facts, no chassis -> links empty, NOT an error.
    spec = _switch_spec()
    site = _switch_site([])
    inv = resolve_inventory(
        spec, site, _graph(spec), role_defaults=shipped_role_defaults(site.where), discovered=None
    )
    assert inv is not None
    assert inv.links == []


def test_chassis_fabric_without_cables_errors():
    spec = FabricSpec.model_validate(
        {
            "fabric": "ares",
            "topology": "clos",
            "size": {"spines": 1, "leaves": 1, "hosts_per_leaf": 4},
        }
    )
    site = SiteSpec.model_validate(
        {
            "site": "s",
            "where": "physical-l2",
            "inventory": {
                "spines": ["spine-a.example.com"],
                "leaves": ["leaf-a.example.com"],
                "credentials": "lab",
                "chassis": {"kind": "keysight-aresone", "host": "aresone1.example.com"},
                "cables": [],
            },
        }
    )
    with pytest.raises(ValueError, match="no cable plant"):
        resolve_inventory(
            spec,
            site,
            _graph(spec),
            role_defaults=shipped_role_defaults(site.where),
            discovered=None,
        )


def test_authored_and_discovered_cable_conflict_is_loud():
    # Same `a` endpoint, different `b` on each side: a physical contradiction,
    # not resolvable by silent precedence.
    inline = [{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet0"]}]
    spec = _switch_spec()
    site = _switch_site(inline)
    discovered = SiteDiscovered(
        cables=[{"a": ["spine1", "Ethernet0"], "b": ["leaf1", "Ethernet1"]}]
    )
    with pytest.raises(ValueError, match=r"conflicts.*Ethernet0.*Ethernet1"):
        resolve_inventory(
            spec,
            site,
            _graph(spec),
            role_defaults=shipped_role_defaults(site.where),
            discovered=discovered,
        )

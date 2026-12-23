from pathlib import Path

import pytest
import yaml

from fabricgym._application.fabric_resolver import resolve_spec
from fabricgym._domain.fabric.site import LOCAL_SITE

REPO_FABRIC = Path(__file__).resolve().parents[3] / "fabric"


def _spec(tmp_path, addressing=None, roles=None, nodes=None, size=None):
    body = {
        "fabric": "ap",
        "topology": "clos",
        "size": size or {"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
    }
    if addressing:
        body["addressing"] = addressing
    if roles:
        body["roles"] = roles
    if nodes:
        body["nodes"] = nodes
    p = tmp_path / "ap.yaml"
    p.write_text(yaml.safe_dump(body))
    return p


def test_qos_vocabulary_enforced(tmp_path):
    p = _spec(tmp_path, roles={"leaf": {"qos": "bogus"}})
    with pytest.raises(ValueError, match="qos 'bogus'.*roce-lossless"):
        resolve_spec(p, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])


def _build_bound(tmp_path, *, roles=None, nodes=None, size=None, links=None):
    from fabricgym._application.fabric_build import build_topology
    from fabricgym._cli.fabric import _discover_profiles_from_binding

    p = _spec(
        tmp_path,
        roles=roles,
        nodes=nodes,
        size=size,
        addressing={"links": links} if links else None,
    )
    rs = resolve_spec(p, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
    profiles, _paths = _discover_profiles_from_binding(rs.role_binding, [REPO_FABRIC])
    return build_topology(
        name=rs.name,
        template_defn=rs.template_defn,
        params=dict(rs.params),
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_name,
        platform_mapping=rs.platform_mapping,
        inventory=rs.inventory,
        binding_label=rs.binding_label,
        link_addresses=rs.link_addresses,
    )


def test_role_level_qos_applies_to_every_leaf_bound_node(tmp_path):
    """T7/M2: `qos: roce-lossless` at the leaf role tier cascades to every
    leaf node's BoundNode.qos through the real resolve_spec -> build_topology
    chain (not just RoleBinding.qos_defaults in isolation)."""
    bound = _build_bound(
        tmp_path,
        roles={"leaf": {"qos": "roce-lossless"}},
        size={"spines": 1, "leaves": 3, "hosts_per_leaf": 0},
    )
    leaves = [n for n in bound.nodes if n.name.startswith("leaf")]
    assert len(leaves) == 3
    assert all(n.qos == "roce-lossless" for n in leaves)
    # Non-leaf roles are unaffected.
    assert all(n.qos is None for n in bound.nodes if not n.name.startswith("leaf"))


def test_node_level_qos_override_beats_role_default(tmp_path):
    """T7/M2: a `spec.nodes.<leaf>.qos` override wins over the role-level
    cascade for that node, leaving siblings on the role default.

    QOS_VOCABULARY currently has exactly one member (`roce-lossless`), so
    there is no second legal value to swap to at the node tier; the override
    is demonstrated the other direction instead — no role-level `qos` is set
    at all here, so every leaf's qos comes purely from `qos_for`'s "per-node
    override, else role default" precedence (binding.py), not the cascade
    (fabric_resolver._merge_tier) picking it up from a role default that
    doesn't exist."""
    bound = _build_bound(
        tmp_path,
        nodes={"leaf1": {"qos": "roce-lossless"}},
        size={"spines": 1, "leaves": 2, "hosts_per_leaf": 0},
    )
    nodes = {n.name: n for n in bound.nodes}
    assert nodes["leaf1"].qos == "roce-lossless"
    assert nodes["leaf2"].qos is None


def test_explicit_link_ip_overrides_allocation(tmp_path):
    # Full build: allocate, then the planned IP wins on the planned link.
    from fabricgym._application.fabric_build import build_topology
    from fabricgym._cli.fabric import _discover_profiles_from_binding

    p = _spec(
        tmp_path,
        addressing={
            "links": [
                {
                    "a": ["spine1", 1],
                    "b": ["leaf1", 1],
                    "a_ip": "192.168.0.0/31",
                    "b_ip": "192.168.0.1/31",
                }
            ]
        },
    )
    rs = resolve_spec(p, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
    profiles, _paths = _discover_profiles_from_binding(rs.role_binding, [REPO_FABRIC])
    bound = build_topology(
        name=rs.name,
        template_defn=rs.template_defn,
        params=dict(rs.params),
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_name,
        platform_mapping=rs.platform_mapping,
        inventory=rs.inventory,
        binding_label=rs.binding_label,
        link_addresses=rs.link_addresses,
    )

    nodes = {n.name: n for n in bound.nodes}
    spine1 = nodes["spine1"]
    leaf1 = nodes["leaf1"]

    spine_iface = next(i for i in spine1.interfaces if i.port_index == 1)
    assert spine_iface.ip == "192.168.0.0"
    assert spine_iface.prefix_len == 31

    leaf_iface_to_spine = next(i for i in leaf1.interfaces if i.port_index == 1)
    assert leaf_iface_to_spine.ip == "192.168.0.1"
    assert leaf_iface_to_spine.prefix_len == 31

    # The leaf<->host link (leaf1 port 2) is untouched by the explicit plan
    # and keeps whatever the allocator assigned.
    leaf_iface_to_host = next(i for i in leaf1.interfaces if i.port_index == 2)
    assert leaf_iface_to_host.ip is not None
    assert leaf_iface_to_host.ip not in ("192.168.0.0", "192.168.0.1")


def _build(tmp_path, addressing):
    from fabricgym._application.fabric_build import build_topology
    from fabricgym._cli.fabric import _discover_profiles_from_binding

    p = _spec(tmp_path, addressing=addressing)
    rs = resolve_spec(p, site=LOCAL_SITE, read_dirs=[REPO_FABRIC])
    profiles, _paths = _discover_profiles_from_binding(rs.role_binding, [REPO_FABRIC])
    return build_topology(
        name=rs.name,
        template_defn=rs.template_defn,
        params=dict(rs.params),
        role_binding=rs.role_binding,
        profiles=profiles,
        platform_name=rs.platform_name,
        platform_mapping=rs.platform_mapping,
        inventory=rs.inventory,
        binding_label=rs.binding_label,
        link_addresses=rs.link_addresses,
    )


def test_duplicate_link_endpoint_raises(tmp_path):
    # Two entries plan different IPs for the same (node, port) endpoint.
    with pytest.raises(
        ValueError,
        match=r"endpoint \('leaf1', 1\) more than once \(192\.168\.0\.1/31 vs 192\.168\.9\.1/31\)",
    ):
        _build(
            tmp_path,
            addressing={
                "links": [
                    {
                        "a": ["spine1", 1],
                        "b": ["leaf1", 1],
                        "a_ip": "192.168.0.0/31",
                        "b_ip": "192.168.0.1/31",
                    },
                    {
                        "a": ["spine1", 2],
                        "b": ["leaf1", 1],
                        "a_ip": "192.168.9.0/31",
                        "b_ip": "192.168.9.1/31",
                    },
                ]
            },
        )


def test_malformed_link_ip_raises(tmp_path):
    with pytest.raises(ValueError, match=r"IP '192\.168\.0\.0' must be CIDR notation"):
        _build(
            tmp_path,
            addressing={
                "links": [
                    {
                        "a": ["spine1", 1],
                        "b": ["leaf1", 1],
                        "a_ip": "192.168.0.0",
                        "b_ip": "192.168.0.1/31",
                    }
                ]
            },
        )


def test_router_id_follows_link_override_on_first_port(tmp_path):
    """A link override covering a BGP node's first port moves its fabric IP,
    so the stamped router_id must be the overridden address -- deploy renders
    `bgp router-id` from the bound's first interface, and a router_id left at
    the allocator's value would make every re-deploy halt on a bgp conflict."""
    bound = _build_bound(
        tmp_path,
        links=[
            {
                "a": ["spine1", 1],
                "b": ["leaf1", 1],
                "a_ip": "203.0.113.0/31",
                "b_ip": "203.0.113.1/31",
            }
        ],
    )
    nodes = {n.name: n for n in bound.nodes}
    assert nodes["spine1"].interfaces[0].ip == "203.0.113.0"
    assert nodes["spine1"].router_id == "203.0.113.0"
    assert nodes["leaf1"].interfaces[0].ip == "203.0.113.1"
    assert nodes["leaf1"].router_id == "203.0.113.1"

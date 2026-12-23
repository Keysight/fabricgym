"""Resolver: cascade, capability gate, binding/inventory synthesis.

FabricSpec sheds `where`/`inventory`/`credentials` to SiteSpec (fabric/site
split, docs/site/contributing/design/fabric-model.md#d-two-files). Physical inventory nodes are keyed by fabric node
name now (docs/site/contributing/design/fabric-model.md#d-canonical-names), not by the host's first DNS label — see
tests/unit/application/test_fabric_resolver_split.py for the seam-level
coverage of that; this file keeps the cascade/profile/chassis/gnmi-gate unit
coverage, updated to the (spec, site) shape.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from fabricgym._application.fabric_resolver import (
    resolve_binding,
    resolve_cascade,
    resolve_inventory,
    resolve_spec,
    resolve_template_and_graph,
)
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.site import LOCAL_SITE, SiteSpec
from fabricgym._domain.fabric.spec import FabricSpec
from tests.platform_helpers import shipped_role_defaults

_FABRIC_ROOT = Path(__file__).parent.parent.parent.parent / "fabric"


def _spec(**kw) -> FabricSpec:
    base = {
        "fabric": "f",
        "topology": "clos",
        "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 4},
    }
    base.update(kw)
    return FabricSpec.model_validate(base)


def _site(where: str = "physical-l2", **kw) -> SiteSpec:
    base = {"site": "s", "where": where}
    base.update(kw)
    return SiteSpec.model_validate(base)


def _graph(spec: FabricSpec):
    _, graph = resolve_template_and_graph(spec)
    return graph


def _clab_bgp():
    return FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 4},
            "roles": {"spine": {"routing": "bird-bgp"}, "leaf": {"routing": "bird-bgp"}},
        }
    )


def test_cascade_shipped_then_role():
    spec = _clab_bgp()
    rc = resolve_cascade(spec, shipped_role_defaults("containerlab"), "spine")
    assert rc.nos == "sonic" and rc.routing == "bird-bgp" and rc.version == "202305"


def test_binding_picks_shipped_profiles():
    spec = _clab_bgp()
    binding = resolve_binding(
        spec, LOCAL_SITE, _graph(spec), role_defaults=shipped_role_defaults(LOCAL_SITE.where)
    )
    assert binding.defaults[NodeRole.SPINE] == "sonic-spine-bgp"
    assert binding.defaults[NodeRole.SUPER_SPINE] == "sonic-spine-bgp"
    assert binding.defaults[NodeRole.LEAF] == "sonic-leaf-bgp"
    assert binding.defaults[NodeRole.RAIL] == "sonic-leaf-bgp"
    assert binding.defaults[NodeRole.HOST] == "netshoot-host"


def test_containerlab_node_override_routes_to_binding_overrides():
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
            "roles": {
                "spine": {"nos": "linux", "routing": "bird-bgp"},
                "leaf": {"nos": "linux", "routing": "bird-bgp"},
                "host": {"nos": "linux"},
            },
            "nodes": {
                "host3": {"mtu": 9000},
                "host4": {"mtu": 9000},
            },
        }
    )
    binding = resolve_binding(
        spec, LOCAL_SITE, _graph(spec), role_defaults=shipped_role_defaults(LOCAL_SITE.where)
    )
    assert binding.overrides["host3"].profile == "netshoot-host"
    assert binding.overrides["host3"].defaults["mtu"] == 9000
    assert "host1" not in binding.overrides


def _explicit_leaf_host_spec(**nodes_override) -> FabricSpec:
    """An explicit-graph fabric with one switch node ("sw1", role leaf) named
    with no spine/leaf/host prefix — the C1 regression fixture: a name-prefix
    heuristic would fall through to the host cascade for this node."""
    return FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "explicit",
            "graph": {
                "nodes": [
                    {"name": "sw1", "role": "leaf"},
                    {"name": "h1", "role": "host"},
                ],
                "links": [{"a": ["sw1", 1], "b": ["h1", 1]}],
            },
            "nodes": nodes_override,
        }
    )


def test_explicit_graph_node_override_binds_actual_graph_role_not_name_prefix():
    # sw1 doesn't start with spine/leaf/host/super_spine/rail; a per-node
    # override must still resolve through the LEAF cascade (its real graph
    # role), not silently fall through to the host cascade (C1).
    spec = _explicit_leaf_host_spec(sw1={"mtu": 9216})
    _, graph = resolve_template_and_graph(spec)
    binding = resolve_binding(
        spec, LOCAL_SITE, graph, role_defaults=shipped_role_defaults(LOCAL_SITE.where)
    )
    assert binding.overrides["sw1"].profile == "sonic-leaf-bgp"  # leaf cascade
    assert binding.overrides["sw1"].defaults["mtu"] == 9216


def test_explicit_graph_verbatim_config_matches_leaf_role_nos(tmp_path):
    # A verbatim config authored for "sonic" on sw1 (role leaf, which resolves
    # to sonic on containerlab) must resolve cleanly — no NOS-mismatch error
    # from a node wrongly classified as the host role.
    spec_data = {
        "fabric": "sw1-verbatim",
        "topology": "explicit",
        "graph": {
            "nodes": [
                {"name": "sw1", "role": "leaf"},
                {"name": "h1", "role": "host"},
            ],
            "links": [{"a": ["sw1", 1], "b": ["h1", 1]}],
        },
        "nodes": {
            "sw1": {"config": {"mode": "verbatim", "source": "sw1.cfg", "nos": "sonic"}},
        },
    }
    spec_path = tmp_path / "sw1-verbatim.yaml"
    spec_path.write_text(yaml.dump(spec_data))
    result = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[_FABRIC_ROOT])
    override = result.role_binding.overrides["sw1"]
    assert override.profile == "sonic-leaf-bgp"
    assert override.config_mode == "verbatim"


def test_gnmi_block_refused_on_kind_without_gnmi():
    # gNMI (site.nodes[<fabric name>].gnmi) only lands on a node whose kind
    # has a gNMI telemetry profile; a linux host with a gnmi block set must
    # fail the build, not be silently accepted (spec §7: unsupported means
    # not accepted).
    spec = _spec(
        topology="clos",
        size={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        roles={"spine": {"routing": "frr-bgp"}, "leaf": {"routing": "frr-bgp"}},
    )
    site = _site(
        where="physical",
        inventory={
            "spines": ["s-a.example.com"],
            "leaves": ["l-a.example.com"],
            "hosts": ["h-a.example.com"],
            "credentials": "sonic-admin",
            "cables": [],
        },
        nodes={
            "spine1": {"gnmi": {"port": 8080, "tls_mode": "mtls-verify", "credential_ref": "ca"}},
            "host1": {"gnmi": {"port": 8080, "tls_mode": "mtls-verify", "credential_ref": "ca"}},
        },
    )
    with pytest.raises(
        ValueError, match="node 'host1': kind 'linux' has no gNMI support; remove its gnmi: block"
    ):
        resolve_inventory(
            spec,
            site,
            _graph(spec),
            role_defaults=shipped_role_defaults(site.where),
            read_dirs=[_FABRIC_ROOT],
        )


def test_containerlab_bad_nodes_key_raises(tmp_path):
    """A nodes: key that matches no template node must raise ValueError."""
    spec_data = {
        "fabric": "bad-clab-nodes",
        "topology": "clos",
        "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        "roles": {"spine": {"routing": "bird-bgp"}, "leaf": {"routing": "bird-bgp"}},
        "nodes": {"host99": {"mtu": 9000}},  # host99 doesn't exist in 2x2x2
    }
    spec_path = tmp_path / "bad-clab-nodes.yaml"
    spec_path.write_text(yaml.dump(spec_data))
    with pytest.raises(ValueError, match="host99"):
        resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[_FABRIC_ROOT])


def test_physical_bad_nodes_key_raises(tmp_path):
    """A fabric `nodes:` key that matches no graph node must raise ValueError
    — the same validation applies on every platform (D7: fabric names are
    canonical everywhere)."""
    spec_data = {
        "fabric": "bad-phys-nodes",
        "topology": "clos",
        "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 0},
        "roles": {"spine": {"routing": "frr-bgp"}, "leaf": {"routing": "frr-bgp"}},
        "nodes": {"typo-node": {"nos": "sonic"}},  # no graph node named "typo-node"
    }
    spec_path = tmp_path / "bad-phys-nodes.yaml"
    spec_path.write_text(yaml.dump(spec_data))
    site = SiteSpec.model_validate({"site": "s2", "where": "physical"})
    with pytest.raises(ValueError, match="typo-node"):
        resolve_spec(spec_path, site=site, read_dirs=[_FABRIC_ROOT])


def test_valid_nodes_key_does_not_raise(tmp_path):
    """A valid nodes: key must not raise — validation must not be over-eager."""
    # Containerlab: host3 is a real node in a 2x2x2 clos (hosts: leaf1→host1,host2 leaf2→host3,host4)
    spec_data = {
        "fabric": "good-clab-nodes",
        "topology": "clos",
        "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        "roles": {
            "spine": {"nos": "linux", "routing": "bird-bgp"},
            "leaf": {"nos": "linux", "routing": "bird-bgp"},
            "host": {"nos": "linux"},
        },
        "nodes": {"host3": {"mtu": 9000}},
    }
    spec_path = tmp_path / "good-clab-nodes.yaml"
    spec_path.write_text(yaml.dump(spec_data))
    # Should not raise
    result = resolve_spec(spec_path, site=LOCAL_SITE, read_dirs=[_FABRIC_ROOT])
    assert result.role_binding.overrides["host3"].defaults["mtu"] == 9000


def test_role_profile_direct_reference_skips_autopick():
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
            "roles": {
                "spine": {"profile": "sonic-spine-frr"},
                "leaf": {"profile": "my-custom-leaf"},
                "host": {"nos": "linux"},
            },
        }
    )
    binding = resolve_binding(
        spec, LOCAL_SITE, _graph(spec), role_defaults=shipped_role_defaults(LOCAL_SITE.where)
    )
    assert binding.defaults[NodeRole.SPINE] == "sonic-spine-frr"
    assert binding.defaults[NodeRole.LEAF] == "my-custom-leaf"  # not in the shortlist
    assert binding.defaults[NodeRole.HOST] == "netshoot-host"


def test_role_profile_with_nos_is_error():
    spec = FabricSpec.model_validate(
        {
            "fabric": "f",
            "topology": "clos",
            "size": {"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
            "roles": {"leaf": {"profile": "my-custom-leaf", "nos": "sonic"}},
        }
    )
    with pytest.raises(ValueError, match="profile.*mutually exclusive|both"):
        resolve_binding(
            spec, LOCAL_SITE, _graph(spec), role_defaults=shipped_role_defaults(LOCAL_SITE.where)
        )


def test_physical_node_profile_drives_kind_and_gnmi_gate():
    # A physical switch role naming a profile directly clears rc.nos; kind (and
    # the gNMI capability gate) must come from the named profile, not the
    # _kind_of(None) -> 'linux' fallback.
    spec = _spec(
        topology="clos",
        size={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
        roles={"leaf": {"profile": "sonic-leaf-frr"}},
    )
    site = _site(
        where="physical",
        inventory={"leaves": ["leaf-a.example.com"], "credentials": "c"},
        nodes={"leaf1": {"gnmi": {"port": 50051, "credential_ref": "m"}}},
    )
    inv = resolve_inventory(
        spec,
        site,
        _graph(spec),
        role_defaults=shipped_role_defaults(site.where),
        read_dirs=[_FABRIC_ROOT],
    )
    n = inv.nodes["leaf1"]
    assert n.kind == "sonic"  # from the profile, not 'linux'
    assert n.gnmi is not None and n.gnmi.port == 50051  # gate saw sonic


def test_physical_node_profile_without_read_dirs_errors():
    spec = _spec(
        topology="clos",
        size={"spines": 1, "leaves": 1, "hosts_per_leaf": 0},
        roles={"leaf": {"profile": "sonic-leaf-frr"}},
    )
    site = _site(where="physical", inventory={"leaves": ["leaf-a.example.com"], "credentials": "c"})
    with pytest.raises(ValueError, match="read_dirs"):
        resolve_inventory(spec, site, _graph(spec), role_defaults=shipped_role_defaults(site.where))


def _aresone_site(**over):
    inv = {
        "spines": ["spine-a.example.com"],
        "leaves": ["leaf-a.example.com"],
        "credentials": "sonic-admin",
        "chassis": {
            "kind": "keysight-aresone",
            "host": "aresone1.example.com",
            "credentials": "aresone-admin",
        },
        "cables": [
            {"a": ["leaf1", "Ethernet32"], "b": ["aresone1", "1.1.1"]},
            {"a": ["leaf1", "Ethernet36"], "b": ["aresone1", "1.1.2"]},
        ],
    }
    inv.update(over)
    return _site(where="physical-l2", inventory=inv)


def _aresone_spec() -> FabricSpec:
    return _spec(topology="clos", size={"spines": 1, "leaves": 1, "hosts_per_leaf": 4})


def test_chassis_materializes_one_ixos_node_per_cabled_port():
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    assert {k for k in inv.nodes if k.startswith("aresone1-")} == {
        "aresone1-1-1-1",
        "aresone1-1-1-2",
    }
    n = inv.nodes["aresone1-1-1-1"]
    assert n.kind == "ixos"
    assert n.host == "aresone1.example.com"
    assert n.role == NodeRole("host")
    assert n.chassis == "aresone1"
    assert n.ports == ["1.1.1"]


def test_chassis_credentials_distinct_from_switches():
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    assert inv.nodes["aresone1-1-1-1"].credentials == "aresone-admin"
    assert inv.nodes["spine1"].credentials == "sonic-admin"


def test_chassis_cable_endpoints_rewritten_to_materialized_keys():
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    chassis_link_targets = {
        end[0] for lk in inv.links for end in (lk.a, lk.b) if end[0].startswith("aresone1-")
    }
    assert chassis_link_targets == {"aresone1-1-1-1", "aresone1-1-1-2"}
    # No raw chassis-ref endpoint survives.
    assert all(end[0] != "aresone1" for lk in inv.links for end in (lk.a, lk.b))


def test_host_profile_is_aresone_when_chassis_present():
    spec = _aresone_spec()
    rb = resolve_binding(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    assert rb.defaults[NodeRole("host")] == "keysight-aresone-host"


def test_chassis_port_nodes_take_host_role_l1_speed_mode():
    # The host profile is forced from the chassis kind, so roles.host's
    # l1_speed_mode is the only spec-side way to set the chassis L1 mode.
    spec = _spec(
        topology="clos",
        size={"spines": 1, "leaves": 1, "hosts_per_leaf": 4},
        roles={"host": {"l1_speed_mode": "400g_pam4_106g_kp4_fec"}},
    )
    inv = resolve_inventory(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    chassis_nodes = {k: n for k, n in inv.nodes.items() if k.startswith("aresone1-")}
    assert set(chassis_nodes) == {"aresone1-1-1-1", "aresone1-1-1-2"}
    assert {n.l1_speed_mode for n in chassis_nodes.values()} == {"400g_pam4_106g_kp4_fec"}
    # Switches don't inherit the host role's mode.
    assert inv.nodes["leaf1"].l1_speed_mode is None


def test_chassis_port_nodes_leave_l1_speed_mode_to_profile_when_unset():
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site().where),
    )
    assert inv.nodes["aresone1-1-1-1"].l1_speed_mode is None


def test_emulator_nos_without_chassis_errors():
    spec = _spec(roles={"host": {"nos": "keysight-aresone"}})
    with pytest.raises(ValueError, match="requires an .inventory.chassis. block"):
        resolve_binding(
            spec, LOCAL_SITE, _graph(spec), role_defaults=shipped_role_defaults(LOCAL_SITE.where)
        )


def test_chassis_kind_must_be_emulator():
    site = _site(
        where="physical-l2",
        inventory={
            "leaves": ["leaf-a.example.com"],
            "chassis": {"kind": "sonic", "host": "x.example.com"},
        },
    )
    spec = _spec()
    with pytest.raises(ValueError, match="not an emulator NOS"):
        resolve_binding(spec, site, _graph(spec), role_defaults=shipped_role_defaults(site.where))


def test_chassis_fan_out_tracks_cabled_port_count():
    # Only 4 chassis ports cabled -> exactly 4 ixos nodes.
    cables = [
        {"a": ["leaf1", f"Ethernet{32 + 4 * i}"], "b": ["aresone1", f"1.{i + 1}.1"]}
        for i in range(4)
    ]
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(cables=cables),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site(cables=cables).where),
    )
    assert {k for k in inv.nodes if k.startswith("aresone1-")} == {
        "aresone1-1-1-1",
        "aresone1-1-2-1",
        "aresone1-1-3-1",
        "aresone1-1-4-1",
    }


def test_chassis_supports_two_token_port_ids():
    # A coarser fan-out (e.g. 400G ports named "1.1", "1.2") materializes
    # keys with the dotted->dashed scheme.
    cables = [
        {"a": ["leaf1", "Ethernet0"], "b": ["aresone1", "1.1"]},
        {"a": ["leaf1", "Ethernet4"], "b": ["aresone1", "1.2"]},
    ]
    spec = _aresone_spec()
    inv = resolve_inventory(
        spec,
        _aresone_site(cables=cables),
        _graph(spec),
        role_defaults=shipped_role_defaults(_aresone_site(cables=cables).where),
    )
    keys = {k for k in inv.nodes if k.startswith("aresone1-")}
    assert keys == {"aresone1-1-1", "aresone1-1-2"}
    assert inv.nodes["aresone1-1-1"].ports == ["1.1"]


def test_l2_cascade_roles_plus_nodes():
    spec = _spec(
        roles={"leaf": {"l2": {"vlan": 3, "tagged": False}}},
        nodes={"leaf1": {"l2": {"svi_ip": "192.168.3.1/24"}}},
    )
    binding = resolve_binding(
        spec,
        _site("physical-l2"),
        _graph(spec),
        role_defaults=shipped_role_defaults(_site("physical-l2").where),
    )
    role_l2 = binding.l2_defaults[NodeRole.LEAF]
    assert role_l2.vlan == 3
    assert role_l2.member_links == "all"  # resolved() applied the default
    node_l2 = binding.l2_for("leaf1", NodeRole.LEAF)
    assert node_l2 is not None
    assert node_l2.vlan == 3  # roles-tier vlan survived the nodes-tier merge
    assert node_l2.svi_ip == "192.168.3.1/24"
    # Non-overridden leaves fall through to the role default (no svi).
    other = binding.l2_for("leaf2", NodeRole.LEAF)
    assert other is not None and other.svi_ip is None


def test_l2_without_vlan_fails_loudly():
    spec = _spec(nodes={"leaf1": {"l2": {"svi_ip": "192.168.3.1/24"}}})
    with pytest.raises(ValueError, match="vlan") as exc_info:
        resolve_binding(
            spec,
            _site("physical-l2"),
            _graph(spec),
            role_defaults=shipped_role_defaults(_site("physical-l2").where),
        )
    assert "nodes.leaf1" in str(exc_info.value)


def test_l2_without_vlan_at_role_tier_names_the_role():
    spec = _spec(roles={"leaf": {"l2": {"svi_ip": "192.168.3.1/24"}}})
    with pytest.raises(ValueError, match="vlan") as exc_info:
        resolve_binding(
            spec,
            _site("physical-l2"),
            _graph(spec),
            role_defaults=shipped_role_defaults(_site("physical-l2").where),
        )
    assert "roles.leaf" in str(exc_info.value)


def test_no_l2_declared_means_no_l2_anywhere():
    spec = _spec()
    binding = resolve_binding(
        spec,
        _site("physical-l2"),
        _graph(spec),
        role_defaults=shipped_role_defaults(_site("physical-l2").where),
    )
    assert binding.l2_defaults == {}
    assert binding.l2_for("leaf1", NodeRole.LEAF) is None


def _bind_physical_l2(spec: FabricSpec):
    site = _site("physical-l2")
    return resolve_binding(
        spec,
        site,
        _graph(spec),
        role_defaults=shipped_role_defaults(site.where),
    )


def test_counter_poll_cascades_fieldwise():
    spec = _spec(
        roles={"leaf": {"counter_poll": {"port_ms": 100}}},
        nodes={"leaf1": {"counter_poll": {"queue_watermark_ms": 200}}},
    )
    binding = _bind_physical_l2(spec)
    leaf1 = binding.counter_poll_for("leaf1", NodeRole.LEAF)
    assert leaf1 is not None
    assert (leaf1.port_ms, leaf1.queue_watermark_ms, leaf1.pg_watermark_ms) == (100, 200, None)
    leaf2 = binding.counter_poll_for("leaf2", NodeRole.LEAF)
    assert leaf2 is not None
    assert (leaf2.port_ms, leaf2.queue_watermark_ms, leaf2.pg_watermark_ms) == (100, None, None)
    assert binding.counter_poll_for("spine1", NodeRole.SPINE) is None


def test_counter_poll_defaults_tier_reaches_switches_not_hosts():
    spec = _spec(defaults={"counter_poll": {"port_ms": 100}})
    binding = _bind_physical_l2(spec)
    assert binding.counter_poll_for("spine1", NodeRole.SPINE) is not None
    assert binding.counter_poll_for("leaf1", NodeRole.LEAF) is not None
    assert binding.counter_poll_for("host1", NodeRole.HOST) is None


@pytest.mark.parametrize(
    "kw",
    [
        {"roles": {"host": {"counter_poll": {"port_ms": 100}}}},
        {"nodes": {"host1": {"counter_poll": {"port_ms": 100}}}},
    ],
)
def test_counter_poll_refused_on_hosts(kw):
    spec = _spec(**kw)
    with pytest.raises(ValueError, match="switch roles only"):
        _bind_physical_l2(spec)


def test_counter_poll_empty_block_refused():
    with pytest.raises(ValueError, match="at least one"):
        _spec(roles={"leaf": {"counter_poll": {}}})


def test_counter_poll_zero_interval_refused():
    with pytest.raises(ValueError):
        _spec(roles={"leaf": {"counter_poll": {"port_ms": 0}}})

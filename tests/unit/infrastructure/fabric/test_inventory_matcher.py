"""Unit tests for InventoryMatcher: role assignment, cable assignment, error formatting."""

from __future__ import annotations

from pathlib import Path

import pytest

from fabricgym._domain.fabric.binding import RoleBinding
from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole
from fabricgym._domain.fabric.inventory import PhysicalInventory
from fabricgym._domain.fabric.match_result import MatchResult
from fabricgym._infrastructure.fabric.inventory_matcher import InventoryMatcher

FIX = Path(__file__).parent.parent.parent.parent / "fixtures" / "inventories"


def _binding() -> RoleBinding:
    return RoleBinding(
        defaults={
            NodeRole.SPINE: "sonic-spine-frr",
            NodeRole.LEAF: "sonic-leaf-frr",
            NodeRole.HOST: "netshoot-host",
        }
    )


def _clos_2x2_graph() -> ExpandedGraph:
    """A clos with 2 spines, 2 leaves, 1 cable per spine-leaf pair."""
    return ExpandedGraph(
        nodes=[
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
            GraphNode(name="spine2", role=NodeRole.SPINE, tier=1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=2),
            GraphNode(name="leaf2", role=NodeRole.LEAF, tier=2),
        ],
        links=[
            GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1),
            GraphLink(src_node="spine1", src_port=2, dst_node="leaf2", dst_port=1),
            GraphLink(src_node="spine2", src_port=1, dst_node="leaf1", dst_port=2),
            GraphLink(src_node="spine2", src_port=2, dst_node="leaf2", dst_port=2),
        ],
    )


def _multi_uplink_graph(uplinks: int) -> ExpandedGraph:
    """clos with 2 spines, 2 leaves, *uplinks* cables per spine-leaf pair."""
    nodes = [
        GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
        GraphNode(name="spine2", role=NodeRole.SPINE, tier=1),
        GraphNode(name="leaf1", role=NodeRole.LEAF, tier=2),
        GraphNode(name="leaf2", role=NodeRole.LEAF, tier=2),
    ]
    links: list[GraphLink] = []
    for spine_idx in (1, 2):
        for leaf_idx in (1, 2):
            for u in range(1, uplinks + 1):
                src_port = (leaf_idx - 1) * uplinks + u
                dst_port = (spine_idx - 1) * uplinks + u
                links.append(
                    GraphLink(
                        src_node=f"spine{spine_idx}",
                        src_port=src_port,
                        dst_node=f"leaf{leaf_idx}",
                        dst_port=dst_port,
                    )
                )
    return ExpandedGraph(nodes=nodes, links=links)


class TestRoleAssignment:
    def test_natural_ordered_assignment_2x2(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2.yaml")
        matcher = InventoryMatcher(_binding(), inv)
        result = matcher.match(_clos_2x2_graph())
        assert isinstance(result, MatchResult)
        assert result.node_assignments["spine1"].host == "spine-a.test.local"
        assert result.node_assignments["spine2"].host == "spine-b.test.local"
        assert result.node_assignments["leaf1"].host == "leaf-a.test.local"
        assert result.node_assignments["leaf2"].host == "leaf-b.test.local"

    def test_assignment_pulls_credentials_from_inventory_cascade(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2.yaml")
        matcher = InventoryMatcher(_binding(), inv)
        result = matcher.match(_clos_2x2_graph())
        # All nodes use the inventory default `sonic-admin`
        for assigned in result.node_assignments.values():
            assert assigned.credentials == "sonic-admin"

    def test_template_wants_more_spines_than_inventory_provides(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2.yaml")
        graph = ExpandedGraph(
            nodes=[
                GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
                GraphNode(name="spine2", role=NodeRole.SPINE, tier=1),
                GraphNode(name="spine3", role=NodeRole.SPINE, tier=1),
                GraphNode(name="leaf1", role=NodeRole.LEAF, tier=2),
                GraphNode(name="leaf2", role=NodeRole.LEAF, tier=2),
            ],
            links=[
                GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1),
                GraphLink(src_node="spine1", src_port=2, dst_node="leaf2", dst_port=1),
                GraphLink(src_node="spine2", src_port=1, dst_node="leaf1", dst_port=2),
                GraphLink(src_node="spine2", src_port=2, dst_node="leaf2", dst_port=2),
            ],
        )
        matcher = InventoryMatcher(_binding(), inv)
        with pytest.raises(ValueError) as excinfo:
            matcher.match(graph)
        msg = str(excinfo.value)
        assert "3" in msg and "spine" in msg
        assert "spine-a" in msg and "spine-b" in msg

    def test_3spine_inventory_with_2spine_template_picks_first_two_in_order(self):
        """Inventory has 3 spines; template wants 2; the first two in natural order are picked deterministically."""
        inv = PhysicalInventory.load_yaml(FIX / "clos-3x2.yaml")
        graph = ExpandedGraph(
            nodes=[
                GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
                GraphNode(name="spine2", role=NodeRole.SPINE, tier=1),
                GraphNode(name="leaf1", role=NodeRole.LEAF, tier=2),
                GraphNode(name="leaf2", role=NodeRole.LEAF, tier=2),
            ],
            links=[
                GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1),
                GraphLink(src_node="spine1", src_port=2, dst_node="leaf2", dst_port=1),
                GraphLink(src_node="spine2", src_port=1, dst_node="leaf1", dst_port=2),
                GraphLink(src_node="spine2", src_port=2, dst_node="leaf2", dst_port=2),
            ],
        )
        result = InventoryMatcher(_binding(), inv).match(graph)
        assert result.node_assignments["spine1"].host == "spine-a.test.local"
        assert result.node_assignments["spine2"].host == "spine-b.test.local"
        # spine-c is unassigned in this match


class TestInterfaceNameRewriting:
    def test_interface_names_match_inventory_port_names(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2.yaml")
        result = InventoryMatcher(_binding(), inv).match(_clos_2x2_graph())
        # spine1 → spine-a; one cable each to leaf-a and leaf-b.
        names = sorted(result.interface_names[("spine1", port)] for port in (1, 2))
        # Lookup should reveal Ethernet port names from inventory cables.
        for name in names:
            assert name.startswith("Ethernet")

    def test_multi_uplink_assigns_distinct_cables_deterministically(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-4up.yaml")
        graph = _multi_uplink_graph(uplinks=4)
        result = InventoryMatcher(_binding(), inv).match(graph)
        # All 16 spine-leaf endpoints have distinct names per logical node
        spine1_names = {result.interface_names[("spine1", p)] for p in range(1, 9)}
        assert len(spine1_names) == 8, f"got {sorted(spine1_names)}"

    def test_rebuild_is_byte_identical(self):
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-4up.yaml")
        graph = _multi_uplink_graph(uplinks=4)
        a = InventoryMatcher(_binding(), inv).match(graph)
        b = InventoryMatcher(_binding(), inv).match(graph)
        assert a.interface_names == b.interface_names
        assert {k: v.host for k, v in a.node_assignments.items()} == {
            k: v.host for k, v in b.node_assignments.items()
        }


class TestHostResolution:
    """When the inventory has a host node and host-leaf cables, the matcher binds
    every template host onto that physical box and rewrites host-side leaf ports
    from the cable plant.
    """

    @staticmethod
    def _inventory_with_host() -> PhysicalInventory:
        """4 switches + 1 multi-NIC host (shared-host fabric shape).

        Two hosts per leaf via 4 host-NIC cables (2 to each leaf).
        """
        from fabricgym._domain.fabric.inventory import (
            InventoryDefaults,
            InventoryLink,
            InventoryNode,
            PhysicalInventory,
        )

        return PhysicalInventory(
            name="lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "spine-a": InventoryNode(role=NodeRole.SPINE, host="spine-a.test.local"),
                "spine-b": InventoryNode(role=NodeRole.SPINE, host="spine-b.test.local"),
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test.local"),
                "leaf-b": InventoryNode(role=NodeRole.LEAF, host="leaf-b.test.local"),
                "host-a": InventoryNode(
                    role=NodeRole.HOST,
                    host="host-a.test.local",
                    kind="linux",
                    credentials="host-root",
                ),
            },
            links=[
                # spine-leaf cables (one per pair, enough for the 2x2 graph)
                InventoryLink(a=("spine-a", "Ethernet96"), b=("leaf-a", "Ethernet96")),
                InventoryLink(a=("spine-a", "Ethernet112"), b=("leaf-b", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet96"), b=("leaf-a", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet112"), b=("leaf-b", "Ethernet96")),
                # 4 host-leaf cables, 2 per leaf
                InventoryLink(a=("leaf-a", "Ethernet0"), b=("host-a", "enp0s0")),
                InventoryLink(a=("leaf-a", "Ethernet4"), b=("host-a", "enp0s1")),
                InventoryLink(a=("leaf-b", "Ethernet0"), b=("host-a", "enp1s0")),
                InventoryLink(a=("leaf-b", "Ethernet4"), b=("host-a", "enp1s1")),
            ],
        )

    @staticmethod
    def _graph_with_hosts() -> ExpandedGraph:
        """2 spines, 2 leaves, 1 spine-leaf cable per pair, 2 hosts per leaf."""
        nodes = [
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
            GraphNode(name="spine2", role=NodeRole.SPINE, tier=1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=2),
            GraphNode(name="leaf2", role=NodeRole.LEAF, tier=2),
            GraphNode(name="host1", role=NodeRole.HOST, tier=3),
            GraphNode(name="host2", role=NodeRole.HOST, tier=3),
            GraphNode(name="host3", role=NodeRole.HOST, tier=3),
            GraphNode(name="host4", role=NodeRole.HOST, tier=3),
        ]
        links = [
            GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1),
            GraphLink(src_node="spine1", src_port=2, dst_node="leaf2", dst_port=1),
            GraphLink(src_node="spine2", src_port=1, dst_node="leaf1", dst_port=2),
            GraphLink(src_node="spine2", src_port=2, dst_node="leaf2", dst_port=2),
            # 2 hosts on leaf1
            GraphLink(src_node="leaf1", src_port=10, dst_node="host1", dst_port=1),
            GraphLink(src_node="leaf1", src_port=11, dst_node="host2", dst_port=1),
            # 2 hosts on leaf2
            GraphLink(src_node="leaf2", src_port=10, dst_node="host3", dst_port=1),
            GraphLink(src_node="leaf2", src_port=11, dst_node="host4", dst_port=1),
        ]
        return ExpandedGraph(nodes=nodes, links=links)

    def test_all_hosts_map_to_first_inventory_host(self):
        inv = self._inventory_with_host()
        result = InventoryMatcher(_binding(), inv).match(self._graph_with_hosts())
        for h in ("host1", "host2", "host3", "host4"):
            assert h in result.node_assignments
            assert result.node_assignments[h].host == "host-a.test.local"
            assert result.node_assignments[h].kind == "linux"
            assert result.node_assignments[h].credentials == "host-root"

    def test_host_links_get_real_leaf_and_host_ports(self):
        inv = self._inventory_with_host()
        result = InventoryMatcher(_binding(), inv).match(self._graph_with_hosts())
        # Each logical host's interface should be one of host-a's NICs.
        host_nics = {"enp0s0", "enp0s1", "enp1s0", "enp1s1"}
        observed_host = {
            result.interface_names[(h, 1)] for h in ("host1", "host2", "host3", "host4")
        }
        assert observed_host == host_nics
        # Each leaf-side host port should be one of the inventory's host-leaf
        # leaf-side ports (Ethernet0 or Ethernet4).
        leaf_host_ports = {"Ethernet0", "Ethernet4"}
        for leaf_template_node, _host_template_node, port_index in (
            ("leaf1", "host1", 10),
            ("leaf1", "host2", 11),
            ("leaf2", "host3", 10),
            ("leaf2", "host4", 11),
        ):
            assert result.interface_names[(leaf_template_node, port_index)] in leaf_host_ports

    def test_no_inventory_hosts_falls_back_to_skip(self):
        """An inventory with no host nodes leaves host links unbound (template defaults)."""
        inv = PhysicalInventory.load_yaml(FIX / "clos-2x2.yaml")
        result = InventoryMatcher(_binding(), inv).match(self._graph_with_hosts())
        for h in ("host1", "host2", "host3", "host4"):
            assert h not in result.node_assignments
        # Host-side leaf ports stay at template defaults (no entry in interface_names).
        assert ("host1", 1) not in result.interface_names
        assert ("leaf1", 10) not in result.interface_names


class TestVrfPropagation:
    """Per-NIC VRF annotations on inventory hosts surface on AssignedNodes."""

    @staticmethod
    def _inventory_with_vrf():
        from fabricgym._domain.fabric.inventory import (
            InventoryDefaults,
            InventoryLink,
            InventoryNode,
            PhysicalInventory,
        )

        return PhysicalInventory(
            name="vrf-lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "spine-a": InventoryNode(role=NodeRole.SPINE, host="spine-a.test.local"),
                "spine-b": InventoryNode(role=NodeRole.SPINE, host="spine-b.test.local"),
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.test.local"),
                "leaf-b": InventoryNode(role=NodeRole.LEAF, host="leaf-b.test.local"),
                "host0": InventoryNode(
                    role=NodeRole.HOST,
                    host="host0.test.local",
                    kind="linux",
                    credentials="host-admin",
                    vrf_per_interface={
                        "enp0s0": "vrf-fab1",
                        "enp0s1": "vrf-fab2",
                        "enp1s0": "vrf-fab3",
                        "enp1s1": "vrf-fab4",
                    },
                ),
            },
            links=[
                InventoryLink(a=("spine-a", "Ethernet96"), b=("leaf-a", "Ethernet96")),
                InventoryLink(a=("spine-a", "Ethernet112"), b=("leaf-b", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet96"), b=("leaf-a", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet112"), b=("leaf-b", "Ethernet96")),
                InventoryLink(a=("leaf-a", "Ethernet0"), b=("host0", "enp0s0")),
                InventoryLink(a=("leaf-a", "Ethernet4"), b=("host0", "enp0s1")),
                InventoryLink(a=("leaf-b", "Ethernet0"), b=("host0", "enp1s0")),
                InventoryLink(a=("leaf-b", "Ethernet4"), b=("host0", "enp1s1")),
            ],
        )

    def test_host_assigned_node_carries_vrf_for_chosen_nic(self):
        """Each logical host gets the vrf matching its bound NIC."""
        inv = self._inventory_with_vrf()
        graph = TestHostResolution._graph_with_hosts()
        result = InventoryMatcher(_binding(), inv).match(graph)

        host_nics = {
            h: result.interface_names[(h, 1)] for h in ("host1", "host2", "host3", "host4")
        }
        for host_name, nic in host_nics.items():
            expected_vrf = {
                "enp0s0": "vrf-fab1",
                "enp0s1": "vrf-fab2",
                "enp1s0": "vrf-fab3",
                "enp1s1": "vrf-fab4",
            }[nic]
            assert result.node_assignments[host_name].vrf == expected_vrf, (
                f"{host_name} on {nic} should have vrf={expected_vrf}, "
                f"got {result.node_assignments[host_name].vrf}"
            )

    def test_switches_have_no_vrf(self):
        inv = self._inventory_with_vrf()
        graph = TestHostResolution._graph_with_hosts()
        result = InventoryMatcher(_binding(), inv).match(graph)
        for switch in ("spine1", "spine2", "leaf1", "leaf2"):
            assert result.node_assignments[switch].vrf is None

    def test_inventory_without_vrf_per_interface_leaves_hosts_unannotated(self):
        """When inventory has no vrf annotations, host AssignedNodes have vrf=None."""
        inv = TestHostResolution._inventory_with_host()
        graph = TestHostResolution._graph_with_hosts()
        result = InventoryMatcher(_binding(), inv).match(graph)
        for h in ("host1", "host2", "host3", "host4"):
            assert result.node_assignments[h].vrf is None

    def test_partial_vrf_annotation_leaves_unmapped_nics_unannotated(self):
        """If only one NIC is vrf-annotated, exactly one logical host gets vrf set."""
        from fabricgym._domain.fabric.inventory import (
            InventoryDefaults,
            InventoryLink,
            InventoryNode,
            PhysicalInventory,
        )

        inv = PhysicalInventory(
            name="partial-vrf",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "spine-a": InventoryNode(role=NodeRole.SPINE, host="spine-a.t"),
                "spine-b": InventoryNode(role=NodeRole.SPINE, host="spine-b.t"),
                "leaf-a": InventoryNode(role=NodeRole.LEAF, host="leaf-a.t"),
                "leaf-b": InventoryNode(role=NodeRole.LEAF, host="leaf-b.t"),
                "host-a": InventoryNode(
                    role=NodeRole.HOST,
                    host="host-a.t",
                    kind="linux",
                    credentials="host-root",
                    vrf_per_interface={"enp1s0": "vrf-fab3"},  # only one NIC annotated
                ),
            },
            links=[
                InventoryLink(a=("spine-a", "Ethernet96"), b=("leaf-a", "Ethernet96")),
                InventoryLink(a=("spine-a", "Ethernet112"), b=("leaf-b", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet96"), b=("leaf-a", "Ethernet112")),
                InventoryLink(a=("spine-b", "Ethernet112"), b=("leaf-b", "Ethernet96")),
                InventoryLink(a=("leaf-a", "Ethernet0"), b=("host-a", "enp0s0")),
                InventoryLink(a=("leaf-a", "Ethernet4"), b=("host-a", "enp0s1")),
                InventoryLink(a=("leaf-b", "Ethernet0"), b=("host-a", "enp1s0")),
                InventoryLink(a=("leaf-b", "Ethernet4"), b=("host-a", "enp1s1")),
            ],
        )
        graph = TestHostResolution._graph_with_hosts()
        result = InventoryMatcher(_binding(), inv).match(graph)
        annotated = sum(
            1
            for h in ("host1", "host2", "host3", "host4")
            if result.node_assignments[h].vrf is not None
        )
        # Exactly one logical host lands on enp1s0; the other three on unannotated NICs.
        assert annotated == 1

    def test_topology_builder_propagates_vrf_to_bound_node(self):
        """End-to-end: matcher sets AssignedNode.vrf; builder copies into BoundNode.vrf."""
        from fabricgym._application.topology_builder import TopologyBuilder
        from fabricgym._domain.fabric.profile import DeviceProfile, InterfaceNaming
        from fabricgym._domain.fabric.templates.clos import ClosTemplate

        profiles: dict[str, DeviceProfile] = {
            "sonic-spine-frr": DeviceProfile(
                name="sonic-spine-frr",
                kind="sonic",
                nos_version="202012",
                nos_interface_naming=InterfaceNaming(format="Ethernet{n}", start=0, stride=4),
            ),
            "sonic-leaf-frr": DeviceProfile(
                name="sonic-leaf-frr",
                kind="sonic",
                nos_version="202012",
                nos_interface_naming=InterfaceNaming(format="Ethernet{n}", start=0, stride=4),
            ),
            "netshoot-host": DeviceProfile(
                name="netshoot-host",
                kind="linux",
                nos_version="latest",
                nos_interface_naming=InterfaceNaming(format="eth{n}"),
            ),
        }
        inv = self._inventory_with_vrf()
        builder = TopologyBuilder(
            profiles=profiles,
            binding=_binding(),
            platform="physical",
            inventory=inv,
        )
        bound = builder.build(
            name="vrf-bound",
            template=ClosTemplate(),
            params={"spines": 2, "leaves": 2, "hosts_per_leaf": 2},
        )
        host_nodes = {n.name: n for n in bound.nodes if n.role == NodeRole.HOST}
        assert len(host_nodes) == 4
        for hname, hnode in host_nodes.items():
            nic = hnode.interfaces[0].name
            expected_vrf = {
                "enp0s0": "vrf-fab1",
                "enp0s1": "vrf-fab2",
                "enp1s0": "vrf-fab3",
                "enp1s1": "vrf-fab4",
            }[nic]
            assert hnode.vrf == expected_vrf, (
                f"{hname} bound on {nic} expected vrf={expected_vrf}, got {hnode.vrf}"
            )
        for sw_name in ("spine1", "spine2", "leaf1", "leaf2"):
            assert next(n for n in bound.nodes if n.name == sw_name).vrf is None


class TestGnmiPropagation:
    """Per-switch gnmi config on InventoryNode flows through matcher → AssignedNode → BoundNode."""

    @staticmethod
    def _inventory_with_gnmi():
        from fabricgym._domain.fabric.gnmi import GnmiConfig, GnmiTlsMode
        from fabricgym._domain.fabric.inventory import (
            InventoryDefaults,
            InventoryLink,
            InventoryNode,
            PhysicalInventory,
        )

        return PhysicalInventory(
            name="gnmi-lab",
            defaults=InventoryDefaults(kind="sonic", credentials="sonic-admin"),
            nodes={
                "spine1": InventoryNode(
                    role=NodeRole.SPINE,
                    host="spine1.test.local",
                ),
                "spine2": InventoryNode(role=NodeRole.SPINE, host="spine2.test.local"),
                "leaf1": InventoryNode(
                    role=NodeRole.LEAF,
                    host="leaf1.test.local",
                    gnmi=GnmiConfig(
                        port=50051,
                        tls_mode=GnmiTlsMode.MTLS_SKIP_VERIFY,
                        credential_ref="sonic-mtls-client",
                    ),
                ),
                "leaf2": InventoryNode(role=NodeRole.LEAF, host="leaf2.test.local"),
            },
            links=[
                InventoryLink(a=("spine1", "Ethernet0"), b=("leaf1", "Ethernet0")),
                InventoryLink(a=("spine1", "Ethernet4"), b=("leaf2", "Ethernet0")),
                InventoryLink(a=("spine2", "Ethernet0"), b=("leaf1", "Ethernet4")),
                InventoryLink(a=("spine2", "Ethernet4"), b=("leaf2", "Ethernet4")),
            ],
        )

    def test_assigned_node_carries_gnmi_from_inventory(self):
        from fabricgym._domain.fabric.gnmi import GnmiTlsMode

        inv = self._inventory_with_gnmi()
        result = InventoryMatcher(_binding(), inv).match(_clos_2x2_graph())
        leaf_assignment = result.node_assignments["leaf1"]
        assert leaf_assignment.gnmi is not None
        assert leaf_assignment.gnmi.port == 50051
        assert leaf_assignment.gnmi.tls_mode == GnmiTlsMode.MTLS_SKIP_VERIFY
        assert leaf_assignment.gnmi.credential_ref == "sonic-mtls-client"

    def test_assigned_node_gnmi_none_when_inventory_omits_it(self):
        inv = self._inventory_with_gnmi()
        result = InventoryMatcher(_binding(), inv).match(_clos_2x2_graph())
        # leaf2 didn't declare gnmi; both spines didn't either.
        assert result.node_assignments["leaf2"].gnmi is None
        assert result.node_assignments["spine1"].gnmi is None


class TestCableShortageError:
    def test_missing_cable_error_includes_role_assignment_and_matrix(self):
        inv = PhysicalInventory.load_yaml(FIX / "missing-cable.yaml")
        # 2x2 template: needs 1 cable per spine-leaf pair, but spine-b<->leaf-a is missing.
        with pytest.raises(ValueError) as excinfo:
            InventoryMatcher(_binding(), inv).match(_clos_2x2_graph())
        msg = str(excinfo.value)
        # Role assignment summary
        assert "spine1" in msg and "spine2" in msg
        # Cable-count matrix
        assert "leaf-a" in msg and "leaf-b" in msg


def test_matcher_places_host_role_nodes_in_natural_order():
    """HOST-role nodes are matched the same way switches are: natural order, zipped."""
    inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-aresone.yaml")
    binding = RoleBinding(
        defaults={
            NodeRole.SPINE: "sonic-spine-frr",
            NodeRole.LEAF: "sonic-leaf-frr",
            NodeRole.HOST: "keysight-aresone-host",
        }
    )
    graph = ExpandedGraph(
        nodes=[
            GraphNode(name="host1", role=NodeRole.HOST, tier=-1),
            GraphNode(name="host2", role=NodeRole.HOST, tier=-1),
            GraphNode(name="host3", role=NodeRole.HOST, tier=-1),
            GraphNode(name="host4", role=NodeRole.HOST, tier=-1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=0),
            GraphNode(name="leaf2", role=NodeRole.LEAF, tier=0),
        ],
        links=[
            GraphLink(src_node="host1", src_port=1, dst_node="leaf1", dst_port=1),
            GraphLink(src_node="host2", src_port=1, dst_node="leaf1", dst_port=2),
            GraphLink(src_node="host3", src_port=1, dst_node="leaf2", dst_port=1),
            GraphLink(src_node="host4", src_port=1, dst_node="leaf2", dst_port=2),
        ],
    )
    result = InventoryMatcher(binding, inv).match(graph)
    assert result.node_assignments["host1"].host == "aresone1.test.local"
    assert result.node_assignments["host1"].kind == "ixos"
    assert result.interface_names[("host1", 1)] == "1.1.1"
    assert result.interface_names[("host2", 1)] == "1.1.2"


def test_matcher_respects_port_ownership_when_assigning_cables():
    """A template link to host1 must consume a cable whose AresONE-side port
    is owned by aresone-p1 (the sibling host1 mapped to)."""
    inv = PhysicalInventory.load_yaml(FIX / "clos-2x2-aresone.yaml")
    binding = RoleBinding(
        defaults={
            NodeRole.LEAF: "sonic-leaf-frr",
            NodeRole.HOST: "keysight-aresone-host",
        }
    )
    graph = ExpandedGraph(
        nodes=[
            GraphNode(name="host1", role=NodeRole.HOST, tier=-1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=0),
        ],
        links=[GraphLink(src_node="host1", src_port=1, dst_node="leaf1", dst_port=1)],
    )
    result = InventoryMatcher(binding, inv).match(graph)
    assert result.interface_names[("host1", 1)] == "1.1.1"
    assert result.interface_names[("leaf1", 1)] == "Ethernet0"


def test_matcher_orders_ten_or_more_hosts_naturally():
    """host2 binds the second chassis port, not the fifth.

    A lex sort puts the template's host10..host12 between host1 and host2,
    so with 12 hosts on two leaves host2 drew a leaf-b port while the
    template cabled it to leaf1, and the build died with a cable shortage.
    Sibling keys are what the site resolver writes (``<chassis>-<port>``)."""
    nodes: dict[str, dict] = {
        "spine-a": {"role": "spine", "host": "spine-a.test.local"},
        "leaf-a": {"role": "leaf", "host": "leaf-a.test.local"},
        "leaf-b": {"role": "leaf", "host": "leaf-b.test.local"},
    }
    links: list[dict] = []
    for cage, leaf in ((1, "leaf-a"), (2, "leaf-b")):
        for lane in range(1, 7):
            port = f"{cage}.{lane}"
            key = f"ares-{cage}-{lane}"
            nodes[key] = {
                "role": "host",
                "kind": "ixos",
                "chassis": "ares",
                "host": "ares.test.local",
                "ports": [port],
            }
            links.append({"a": [key, port], "b": [leaf, f"Ethernet{lane}"]})
    inv = PhysicalInventory.model_validate(
        {
            "file_kind": "physical_inventory",
            "name": "twelve-hosts",
            "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
            "nodes": nodes,
            "links": links,
        }
    )
    graph_nodes = [
        GraphNode(name="leaf1", role=NodeRole.LEAF, tier=0),
        GraphNode(name="leaf2", role=NodeRole.LEAF, tier=0),
    ]
    graph_links = []
    for h in range(1, 13):
        leaf, port = ("leaf1", h) if h <= 6 else ("leaf2", h - 6)
        graph_nodes.append(GraphNode(name=f"host{h}", role=NodeRole.HOST, tier=-1))
        graph_links.append(GraphLink(src_node=f"host{h}", src_port=1, dst_node=leaf, dst_port=port))
    binding = RoleBinding(
        defaults={NodeRole.LEAF: "sonic-leaf-frr", NodeRole.HOST: "keysight-aresone-host"}
    )
    result = InventoryMatcher(binding, inv).match(
        ExpandedGraph(nodes=graph_nodes, links=graph_links)
    )
    assert result.interface_names[("host2", 1)] == "1.2"
    assert result.interface_names[("host6", 1)] == "1.6"
    assert result.interface_names[("host7", 1)] == "2.1"
    assert result.interface_names[("host12", 1)] == "2.6"


def test_nodes_by_role_orders_numbered_keys_naturally():
    inv = PhysicalInventory.model_validate(
        {
            "file_kind": "physical_inventory",
            "name": "ten-leaves",
            "defaults": {"kind": "sonic", "credentials": "sonic-admin"},
            "nodes": {
                f"leaf{i}": {"role": "leaf", "host": f"leaf{i}.test.local"} for i in (10, 2, 1)
            },
            "links": [],
        }
    )
    assert inv.nodes_by_role(NodeRole.LEAF) == ["leaf1", "leaf2", "leaf10"]

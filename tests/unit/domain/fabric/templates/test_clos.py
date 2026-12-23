import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.templates.clos import ClosTemplate


class TestClosTemplate:
    def test_expand_2spine_2leaf_2host(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=2)
        assert len(graph.nodes_by_role(NodeRole.SPINE)) == 2
        assert len(graph.nodes_by_role(NodeRole.LEAF)) == 2
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 4

    def test_spine_tier(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1)
        for node in graph.nodes_by_role(NodeRole.SPINE):
            assert node.tier == 1

    def test_leaf_tier(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1)
        for node in graph.nodes_by_role(NodeRole.LEAF):
            assert node.tier == 0

    def test_host_tier_and_group(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=2)
        hosts = graph.nodes_by_role(NodeRole.HOST)
        assert hosts[0].group == "leaf1"
        assert hosts[1].group == "leaf1"
        assert hosts[2].group == "leaf2"
        assert hosts[3].group == "leaf2"
        for h in hosts:
            assert h.tier == -1

    def test_full_mesh_links(self):
        graph = ClosTemplate().expand(spines=2, leaves=3, hosts_per_leaf=1)
        fabric_links = [
            lk
            for lk in graph.links
            if not (lk.src_node.startswith("host") or lk.dst_node.startswith("host"))
        ]
        assert len(fabric_links) == 6

    def test_host_links(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=3)
        host_links = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("host") or lk.dst_node.startswith("host")
        ]
        assert len(host_links) == 6

    def test_node_names(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=2)
        names = [n.name for n in graph.nodes]
        assert "spine1" in names and "spine2" in names
        assert "leaf1" in names and "leaf2" in names
        assert "host1" in names and "host4" in names

    def test_port_indices_are_1_based(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1)
        for link in graph.links:
            assert link.src_port >= 1 and link.dst_port >= 1

    def test_zero_hosts_per_leaf(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=0)
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 0

    def test_invalid_params(self):
        with pytest.raises(ValueError):
            ClosTemplate().expand(spines=0, leaves=2, hosts_per_leaf=2)
        with pytest.raises(ValueError):
            ClosTemplate().expand(spines=2, leaves=0, hosts_per_leaf=2)


class TestClosTemplateMultiUplink:
    def test_default_uplinks_is_one(self):
        """Omitting uplinks_per_spine_leaf_pair must preserve the original single-link behavior."""
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=0)
        spine_leaf = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        assert len(spine_leaf) == 4  # 2 spines x 2 leaves x 1 uplink each

    def test_scalar_uplinks_replicates_per_pair(self):
        """uplinks_per_spine_leaf_pair=4 yields four parallel links per (spine, leaf) pair."""
        graph = ClosTemplate().expand(
            spines=2, leaves=2, hosts_per_leaf=0, uplinks_per_spine_leaf_pair=4
        )
        spine_leaf = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        assert len(spine_leaf) == 16  # 2 x 2 x 4

        # Every (spine, leaf) pair has exactly 4 links
        pairs: dict[tuple[str, str], int] = {}
        for lk in spine_leaf:
            pairs[(lk.src_node, lk.dst_node)] = pairs.get((lk.src_node, lk.dst_node), 0) + 1
        assert all(count == 4 for count in pairs.values())
        assert len(pairs) == 4  # one per (spine, leaf) pair

    def test_scalar_uplinks_unique_ports_per_node(self):
        """Each spine-leaf link must occupy a distinct src_port on the spine and dst_port on the leaf."""
        graph = ClosTemplate().expand(
            spines=2, leaves=2, hosts_per_leaf=0, uplinks_per_spine_leaf_pair=4
        )
        src_ports: dict[str, list[int]] = {}
        dst_ports: dict[str, list[int]] = {}
        for lk in graph.links:
            src_ports.setdefault(lk.src_node, []).append(lk.src_port)
            dst_ports.setdefault(lk.dst_node, []).append(lk.dst_port)
        for node, ports in src_ports.items():
            assert len(ports) == len(set(ports)), f"duplicate src_port on {node}: {ports}"
        for node, ports in dst_ports.items():
            assert len(ports) == len(set(ports)), f"duplicate dst_port on {node}: {ports}"

    def test_scalar_uplinks_host_ports_dont_collide(self):
        """When hosts are also present, their leaf-side ports must not collide with multi-uplink spine ports."""
        graph = ClosTemplate().expand(
            spines=2, leaves=2, hosts_per_leaf=2, uplinks_per_spine_leaf_pair=4
        )
        # leaf1 should have 2 spines x 4 uplinks + 2 host links = 10 unique ports
        leaf1_ports = [
            lk.src_port if lk.src_node == "leaf1" else lk.dst_port
            for lk in graph.links
            if lk.src_node == "leaf1" or lk.dst_node == "leaf1"
        ]
        assert len(leaf1_ports) == 10
        assert len(set(leaf1_ports)) == 10

    def test_per_pair_override_nested_dict(self):
        """Nested dict (spine → leaf → count) — YAML-natural form for bindings."""
        graph = ClosTemplate().expand(
            spines=2,
            leaves=2,
            hosts_per_leaf=0,
            uplinks_per_spine_leaf_pair={
                "spine1": {"leaf1": 4},
                "spine2": {"leaf2": 2},
            },
        )
        spine_leaf = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        pairs: dict[tuple[str, str], int] = {}
        for lk in spine_leaf:
            pairs[(lk.src_node, lk.dst_node)] = pairs.get((lk.src_node, lk.dst_node), 0) + 1
        assert pairs[("spine1", "leaf1")] == 4
        assert pairs[("spine2", "leaf2")] == 2
        # Unspecified pairs fall back to the default (1)
        assert pairs[("spine1", "leaf2")] == 1
        assert pairs[("spine2", "leaf1")] == 1

    def test_invalid_uplinks_raises(self):
        with pytest.raises(ValueError):
            ClosTemplate().expand(
                spines=2, leaves=2, hosts_per_leaf=0, uplinks_per_spine_leaf_pair=0
            )
        with pytest.raises(ValueError):
            ClosTemplate().expand(
                spines=2, leaves=2, hosts_per_leaf=0, uplinks_per_spine_leaf_pair=-1
            )


class TestClosTemplate3Tier:
    def test_3tier_node_counts(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        assert len(graph.nodes_by_role(NodeRole.SUPER_SPINE)) == 2
        assert len(graph.nodes_by_role(NodeRole.SPINE)) == 4
        assert len(graph.nodes_by_role(NodeRole.LEAF)) == 4
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 8
        assert len(graph.nodes) == 18

    def test_3tier_super_spine_tier(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        for node in graph.nodes_by_role(NodeRole.SUPER_SPINE):
            assert node.tier == 2

    def test_3tier_super_spine_to_spine_links(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        ss_links = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("superspine") or lk.dst_node.startswith("superspine")
        ]
        assert len(ss_links) == 8  # 2 super-spines x 4 spines

    def test_3tier_spine_to_leaf_links(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        spine_leaf_links = [
            lk
            for lk in graph.links
            if lk.src_node.startswith("spine") and lk.dst_node.startswith("leaf")
        ]
        assert len(spine_leaf_links) == 16  # 4 spines x 4 leaves

    def test_3tier_total_links(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        assert len(graph.links) == 32  # 8 ss-spine + 16 spine-leaf + 8 host

    def test_super_spines_zero_is_2tier(self):
        graph_default = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1)
        graph_zero = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1, super_spines=0)
        assert len(graph_default.nodes) == len(graph_zero.nodes)
        assert len(graph_default.links) == len(graph_zero.links)

    def test_super_spines_negative_raises(self):
        with pytest.raises(ValueError):
            ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1, super_spines=-1)

    def test_3tier_node_names(self):
        graph = ClosTemplate().expand(spines=2, leaves=2, hosts_per_leaf=1, super_spines=2)
        names = [n.name for n in graph.nodes]
        assert "superspine1" in names
        assert "superspine2" in names

    def test_3tier_port_indices(self):
        graph = ClosTemplate().expand(spines=4, leaves=4, hosts_per_leaf=2, super_spines=2)
        for link in graph.links:
            assert link.src_port >= 1 and link.dst_port >= 1

import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.templates.rail_optimized import RailOptimizedTemplate


class TestRailOptimizedTemplate:
    def test_node_counts(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        assert len(graph.nodes_by_role(NodeRole.RAIL)) == 4
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 8
        assert len(graph.nodes) == 12

    def test_rail_role_and_tier(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for node in graph.nodes_by_role(NodeRole.RAIL):
            assert node.role == NodeRole.RAIL
            assert node.tier == 0

    def test_host_role_and_tier(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for node in graph.nodes_by_role(NodeRole.HOST):
            assert node.role == NodeRole.HOST
            assert node.tier == -1

    def test_host_not_grouped(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for node in graph.nodes_by_role(NodeRole.HOST):
            assert node.group is None

    def test_link_count(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        assert len(graph.links) == 32

    def test_host_connects_to_all_rails(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        host1_links = [lk for lk in graph.links if lk.src_node == "host1" or lk.dst_node == "host1"]
        assert len(host1_links) == 4
        connected_rails = set()
        for lk in host1_links:
            other = lk.dst_node if lk.src_node == "host1" else lk.src_node
            connected_rails.add(other)
        assert connected_rails == {"rail1", "rail2", "rail3", "rail4"}

    def test_rail_connects_to_all_hosts(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        rail1_links = [lk for lk in graph.links if lk.src_node == "rail1" or lk.dst_node == "rail1"]
        assert len(rail1_links) == 8
        connected_hosts = set()
        for lk in rail1_links:
            other = lk.dst_node if lk.src_node == "rail1" else lk.src_node
            connected_hosts.add(other)
        expected = {f"host{i}" for i in range(1, 9)}
        assert connected_hosts == expected

    def test_port_indices(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for link in graph.links:
            assert link.src_port >= 1
            assert link.dst_port >= 1

    def test_host_port_numbering(self):
        """host1's port to rail1 is port 1, to rail2 is port 2, etc."""
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for link in graph.links:
            if link.src_node == "host1":
                # src_port should match the rail number
                rail_num = int(link.dst_node.replace("rail", ""))
                assert link.src_port == rail_num

    def test_rail_port_numbering(self):
        """rail1's port to host1 is port 1, to host2 is port 2, etc."""
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        for link in graph.links:
            if link.src_node == "host1":
                # dst_port on the rail should match the host number
                host_num = int(link.src_node.replace("host", ""))
                assert link.dst_port == host_num

    def test_node_names(self):
        graph = RailOptimizedTemplate().expand(rails=4, hosts=8)
        names = {n.name for n in graph.nodes}
        expected_rails = {f"rail{i}" for i in range(1, 5)}
        expected_hosts = {f"host{i}" for i in range(1, 9)}
        assert expected_rails | expected_hosts == names

    def test_single_rail_single_host(self):
        graph = RailOptimizedTemplate().expand(rails=1, hosts=1)
        assert len(graph.nodes) == 2
        assert len(graph.links) == 1

    def test_invalid_rails_zero(self):
        with pytest.raises(ValueError):
            RailOptimizedTemplate().expand(rails=0, hosts=4)

    def test_invalid_hosts_zero(self):
        with pytest.raises(ValueError):
            RailOptimizedTemplate().expand(rails=4, hosts=0)

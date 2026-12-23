import pytest

from fabricgym._domain.fabric.graph import ExpandedGraph, GraphLink, GraphNode, NodeRole


class TestNodeRole:
    def test_roles_exist(self):
        assert NodeRole.SPINE == "spine"
        assert NodeRole.LEAF == "leaf"
        assert NodeRole.HOST == "host"


class TestGraphNode:
    def test_create_spine(self):
        node = GraphNode(name="spine1", role=NodeRole.SPINE, tier=1)
        assert node.name == "spine1"
        assert node.role == NodeRole.SPINE
        assert node.tier == 1
        assert node.group is None

    def test_create_host_with_group(self):
        node = GraphNode(name="host1", role=NodeRole.HOST, tier=-1, group="leaf1")
        assert node.group == "leaf1"


class TestGraphLink:
    def test_create_link(self):
        link = GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1)
        assert link.src_node == "spine1"
        assert link.src_port == 1


class TestExpandedGraph:
    def test_create_graph(self):
        nodes = [
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=0),
            GraphNode(name="host1", role=NodeRole.HOST, tier=-1, group="leaf1"),
        ]
        links = [GraphLink(src_node="spine1", src_port=1, dst_node="leaf1", dst_port=1)]
        graph = ExpandedGraph(nodes=nodes, links=links)
        assert len(graph.nodes) == 3
        assert len(graph.links) == 1

    def test_nodes_by_role(self):
        nodes = [
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
            GraphNode(name="leaf1", role=NodeRole.LEAF, tier=0),
            GraphNode(name="host1", role=NodeRole.HOST, tier=-1, group="leaf1"),
            GraphNode(name="host2", role=NodeRole.HOST, tier=-1, group="leaf1"),
        ]
        graph = ExpandedGraph(nodes=nodes, links=[])
        hosts = graph.nodes_by_role(NodeRole.HOST)
        assert len(hosts) == 2
        assert all(n.role == NodeRole.HOST for n in hosts)

    def test_node_names_unique(self):
        nodes = [
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
            GraphNode(name="spine1", role=NodeRole.SPINE, tier=1),
        ]
        with pytest.raises(ValueError, match="Duplicate node name"):
            ExpandedGraph(nodes=nodes, links=[])

    def test_link_references_valid_nodes(self):
        nodes = [GraphNode(name="spine1", role=NodeRole.SPINE, tier=1)]
        links = [GraphLink(src_node="spine1", src_port=1, dst_node="nonexistent", dst_port=1)]
        with pytest.raises(ValueError, match="references unknown node"):
            ExpandedGraph(nodes=nodes, links=links)

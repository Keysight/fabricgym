import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.templates.point_to_point import PointToPointTemplate


class TestPointToPointTemplate:
    def test_expand_2_hosts(self):
        graph = PointToPointTemplate().expand(hosts=2)
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 2
        assert len(graph.nodes_by_role(NodeRole.LEAF)) == 0
        assert len(graph.links) == 1

    def test_hosts_named(self):
        graph = PointToPointTemplate().expand(hosts=2)
        names = [n.name for n in graph.nodes]
        assert names == ["host1", "host2"]

    def test_direct_link(self):
        graph = PointToPointTemplate().expand(hosts=2)
        link = graph.links[0]
        assert link.src_node == "host1"
        assert link.dst_node == "host2"

    def test_default_hosts(self):
        graph = PointToPointTemplate().expand()
        assert len(graph.nodes) == 2

    def test_rejects_not_2(self):
        with pytest.raises(ValueError, match="exactly 2"):
            PointToPointTemplate().expand(hosts=1)
        with pytest.raises(ValueError, match="exactly 2"):
            PointToPointTemplate().expand(hosts=3)

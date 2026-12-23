import pytest

from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.templates.flat import FlatTemplate


class TestFlatTemplate:
    def test_expand_1switch_4host(self):
        graph = FlatTemplate().expand(switches=1, hosts_per_switch=4)
        assert len(graph.nodes_by_role(NodeRole.LEAF)) == 1
        assert len(graph.nodes_by_role(NodeRole.HOST)) == 4
        assert len(graph.nodes_by_role(NodeRole.SPINE)) == 0

    def test_host_groups(self):
        graph = FlatTemplate().expand(switches=2, hosts_per_switch=2)
        hosts = graph.nodes_by_role(NodeRole.HOST)
        assert hosts[0].group == "switch1"
        assert hosts[2].group == "switch2"

    def test_links(self):
        graph = FlatTemplate().expand(switches=1, hosts_per_switch=3)
        assert len(graph.links) == 3

    def test_switch_uses_leaf_role(self):
        graph = FlatTemplate().expand(switches=1, hosts_per_switch=1)
        assert graph.nodes_by_role(NodeRole.LEAF)[0].tier == 0

    def test_invalid_params(self):
        with pytest.raises(ValueError):
            FlatTemplate().expand(switches=0, hosts_per_switch=2)

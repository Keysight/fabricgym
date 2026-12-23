from fabricgym._domain.fabric.bound import BoundInterface, BoundNode
from fabricgym._domain.fabric.graph import NodeRole


class TestBoundInterfaceL3:
    def test_default_null_l3(self):
        iface = BoundInterface(name="Ethernet0", port_index=1, peer="leaf1", peer_port="Ethernet0")
        assert iface.ip is None
        assert iface.prefix_len is None

    def test_populated_l3(self):
        iface = BoundInterface(
            name="Ethernet0",
            port_index=1,
            peer="leaf1",
            peer_port="Ethernet0",
            ip="32.1.1.0",
            prefix_len=31,
        )
        assert iface.ip == "32.1.1.0"
        assert iface.prefix_len == 31

    def test_round_trip_with_l3(self):
        iface = BoundInterface(
            name="Ethernet0",
            port_index=1,
            peer="leaf1",
            peer_port="Ethernet0",
            ip="32.1.1.0",
            prefix_len=31,
        )
        data = iface.model_dump(mode="json")
        reborn = BoundInterface.model_validate(data)
        assert reborn == iface

    def test_round_trip_without_l3(self):
        iface = BoundInterface(name="Ethernet0", port_index=1, peer="leaf1", peer_port="Ethernet0")
        data = iface.model_dump(mode="json")
        reborn = BoundInterface.model_validate(data)
        assert reborn == iface


class TestBoundNodeBgpFields:
    def _make_node(self, **overrides):
        defaults = {
            "name": "spine1",
            "role": NodeRole.SPINE,
            "tier": 1,
            "profile": "sonic-spine-frr",
            "kind": "sonic",
            "nos_version": "202012",
            "interfaces": [],
        }
        defaults.update(overrides)
        return BoundNode(**defaults)

    def test_default_null_bgp(self):
        node = self._make_node()
        assert node.bgp_asn is None
        assert node.router_id is None

    def test_populated_bgp(self):
        node = self._make_node(bgp_asn=65003, router_id="10.0.0.3")
        assert node.bgp_asn == 65003
        assert node.router_id == "10.0.0.3"

    def test_round_trip_with_bgp(self):
        node = self._make_node(bgp_asn=65003, router_id="10.0.0.3")
        reborn = BoundNode.model_validate(node.model_dump(mode="json"))
        assert reborn == node

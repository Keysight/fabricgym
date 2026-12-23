"""Tests for AddressAllocator override seeding."""

from fabricgym._domain.fabric.bound import BoundInterface, BoundLink, BoundNode, BoundTopology
from fabricgym._domain.fabric.graph import NodeRole
from fabricgym._domain.fabric.platform import AddressingConfig
from fabricgym._infrastructure.fabric.addressing import AddressAllocator


def _default_config() -> AddressingConfig:
    return AddressingConfig(
        source="allocate",
        fabric_base="10.0.0.0/16",
        host_base="10.1.0.0/16",
        fabric_prefix=31,
        host_prefix=24,
    )


def _make_topo() -> BoundTopology:
    """spine1 -- leaf1 -- host1"""
    return BoundTopology(
        name="test",
        template="clos",
        params={"spines": 1, "leaves": 1, "hosts_per_leaf": 1},
        platform="containerlab",
        nodes=[
            BoundNode(
                name="spine1",
                role=NodeRole.SPINE,
                tier=1,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="leaf1",
                role=NodeRole.LEAF,
                tier=0,
                profile="s",
                kind="sonic",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="spine1", peer_port="eth1"),
                    BoundInterface(name="eth2", port_index=2, peer="host1", peer_port="eth1"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
            BoundNode(
                name="host1",
                role=NodeRole.HOST,
                tier=-1,
                group="leaf1",
                profile="l",
                kind="linux",
                nos_version="1",
                interfaces=[
                    BoundInterface(name="eth1", port_index=1, peer="leaf1", peer_port="eth2"),
                ],
                global_config=[],
                interface_config={},
                defaults={},
            ),
        ],
        links=[
            BoundLink(src_node="spine1", src_port="eth1", dst_node="leaf1", dst_port="eth1"),
            BoundLink(src_node="leaf1", src_port="eth2", dst_node="host1", dst_port="eth1"),
        ],
    )


class TestOverrideInterfaceIp:
    def test_override_interface_ip_is_used(self) -> None:
        plan = AddressAllocator(_default_config()).allocate(
            _make_topo(),
            overrides={"spine1": {"interfaces": {"eth1": "10.0.50.0/31"}}},
        )
        assert plan.get_ip("spine1", "eth1") == "10.0.50.0"
        assert plan.get_prefix_len("spine1", "eth1") == 31

    def test_non_overridden_endpoints_still_allocated(self) -> None:
        """Override one side of a link; the other side still gets an IP."""
        plan = AddressAllocator(_default_config()).allocate(
            _make_topo(),
            overrides={"spine1": {"interfaces": {"eth1": "10.0.50.0/31"}}},
        )
        # leaf1 eth1 is the other end of the link; should still get an IP
        assert plan.get_ip("leaf1", "eth1") is not None


class TestOverrideFabricIp:
    def test_override_fabric_ip_for_host(self) -> None:
        plan = AddressAllocator(_default_config()).allocate(
            _make_topo(),
            overrides={"host1": {"fabric_ip": "10.2.0.99"}},
        )
        assert plan.fabric_ip("host1") == "10.2.0.99"


class TestNoCollision:
    def test_auto_allocated_ips_do_not_collide_with_overrides(self) -> None:
        """Override an IP that would normally be auto-assigned; auto should skip it."""
        plan = AddressAllocator(_default_config()).allocate(
            _make_topo(),
            overrides={"spine1": {"fabric_ip": "10.0.0.0"}},
        )
        # 10.0.0.0 is normally the first fabric-link address; the override claims
        # it as spine1's fabric_ip, so no interface may be handed it.
        assert "10.0.0.0" not in plan.all_interface_ips()


class TestNoOverridesBackwardCompat:
    def test_no_overrides_same_as_before(self) -> None:
        """Calling allocate() without overrides produces the same result."""
        config = _default_config()
        topo = _make_topo()
        plan_old = AddressAllocator(config).allocate(topo)
        plan_new = AddressAllocator(config).allocate(topo, overrides=None)
        for node in topo.nodes:
            assert plan_old.fabric_ip(node.name) == plan_new.fabric_ip(node.name)
            for iface in node.interfaces:
                assert plan_old.get_ip(node.name, iface.name) == plan_new.get_ip(
                    node.name, iface.name
                )
